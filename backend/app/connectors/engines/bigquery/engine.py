"""BigQuery engine: validated, read-only, cost-capped SQL.

The client library is synchronous, so calls run in worker threads under asyncio timeouts.
Safety and cost layers beneath the SQL validator:
  * traffic only goes to Google: fixed API endpoint and universe, service-account keys only,
    token_uri forced to Google's (see models.parse_service_account);
  * every query is dry-run first; if it would scan more than `maximum_gb_billed` it is refused
    before running, and the real job also carries maximum_bytes_billed + a job timeout;
  * the dry run must report a SELECT statement (defence in depth against DML/DDL/scripts);
  * the connection test warns when the service account can modify tables
    (testIamPermissions) and checks it can create query jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterable
from typing import Any, ClassVar

from sqlglot import exp, parse_one

from app.connectors.engines.bigquery.models import (
    BIGQUERY_ENDPOINT,
    GOOGLE_TOKEN_URI,
    GOOGLE_UNIVERSE,
    BigQueryConfig,
    BigQuerySecret,
)
from app.connectors.results import QueryResult, ResultColumn, to_jsonable
from app.connectors.sdk import (
    ColumnInfo,
    ConnectorError,
    ObjectInfo,
    SchemaSnapshot,
    SourceContext,
    SqlQueryEngine,
    StageRecorder,
    TestReport,
)

MAX_DATASETS = 200
MAX_OBJECTS = 500  # each table needs its own metadata call
# bigquery.readonly can't create query jobs; jobs need the full bigquery scope. The service
# account's IAM roles (Data Viewer + Job User) are what actually limit it to reading.
QUERY_SCOPES = ("https://www.googleapis.com/auth/bigquery",)
WRITE_PERMISSIONS = (
    "bigquery.tables.updateData",
    "bigquery.tables.update",
    "bigquery.tables.delete",
)
STAGES = [
    ("auth", "Signed in"),
    ("jobs", "Can run queries"),
    ("privileges", "Read-only access"),
    ("metadata", "Tables visible"),
]
_ORDER = [key for key, _ in STAGES]
CASE_CACHE_TTL = 300.0

ClientFactory = Callable[[SourceContext], Any]

# (tenant_id, source_id) -> (expires_at, {lower dataset: dataset}, {lower ds: {lower t: t}})
_case_cache: dict[tuple[str, str], tuple[float, dict[str, str], dict[str, dict[str, str]]]] = {}


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f} GB"


def type_label(field: Any) -> str:
    """BigQuery field type, with RECORD sub-fields spelled out: RECORD<a STRING, b INT64>."""
    base = str(field.field_type).upper()
    if base in ("RECORD", "STRUCT"):
        inner = ", ".join(f"{f.name} {type_label(f)}" for f in (field.fields or ()))
        base = f"RECORD<{inner}>"
    if str(getattr(field, "mode", "") or "").upper() == "REPEATED":
        base = f"ARRAY<{base}>"
    return base


def map_columns(schema: Iterable[Any]) -> list[ColumnInfo]:
    """Top-level columns only. A RECORD is one column (its sub-fields are in the type):
    the validator can't check `rec.field` paths, and hiding a sub-field couldn't be enforced
    while its parent is selectable, so exposure works per top-level column."""
    return [
        ColumnInfo(
            name=str(f.name),
            type=type_label(f),
            nullable=str(getattr(f, "mode", "NULLABLE") or "NULLABLE").upper() != "REQUIRED",
        )
        for f in schema
    ]


def _default_client(ctx: SourceContext) -> Any:
    from google.api_core.client_options import ClientOptions
    from google.cloud import bigquery
    from google.oauth2 import service_account

    cfg, secret = _cfg(ctx)
    info = dict(secret.info())
    info["token_uri"] = GOOGLE_TOKEN_URI  # never anything else
    info["universe_domain"] = GOOGLE_UNIVERSE
    credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
        info, scopes=list(QUERY_SCOPES)
    )
    return bigquery.Client(
        project=cfg.project_id,
        credentials=credentials,
        location=cfg.location,
        # Explicit endpoint: ignores BIGQUERY_EMULATOR_HOST and any other override.
        client_options=ClientOptions(
            api_endpoint=BIGQUERY_ENDPOINT, universe_domain=GOOGLE_UNIVERSE
        ),
    )


def _cfg(ctx: SourceContext) -> tuple[BigQueryConfig, BigQuerySecret]:
    cfg, secret = ctx.config, ctx.secret
    assert isinstance(cfg, BigQueryConfig) and isinstance(secret, BigQuerySecret)  # noqa: S101
    return cfg, secret


def scrub(ctx: SourceContext, text: str) -> str:
    """ctx.scrub plus the key's inner values (they appear unescaped in library errors)."""
    text = ctx.scrub(text)
    _, secret = _cfg(ctx)
    with contextlib.suppress(Exception):
        info = secret.info()
        for key in ("private_key", "private_key_id"):
            value = info.get(key)
            if isinstance(value, str) and len(value) >= 4:
                text = text.replace(value, "****")
                for line in value.splitlines():
                    if len(line) >= 16 and "PRIVATE KEY" not in line:
                        text = text.replace(line, "****")
    return text


def _error_reason(exc: BaseException) -> str | None:
    errors = getattr(exc, "errors", None)
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        reason = errors[0].get("reason")
        return str(reason) if reason else None
    return None


def classify_error(exc: BaseException) -> tuple[str, str]:
    code = getattr(exc, "code", None)
    text = str(exc).lower()
    name = type(exc).__name__
    if name in ("RefreshError", "DefaultCredentialsError") or code == 401:
        return "auth", "Google rejected the service account key. Check that it is active."
    if code == 403 or "permission" in text or "access denied" in text:
        return "auth", "The service account isn't allowed to do this. See the setup help."
    if code == 404:
        return "auth", "The project or dataset wasn't found (or the account can't see it)."
    if isinstance(exc, (TimeoutError, OSError)) or "timed out" in text or "deadline" in text:
        return "auth", "BigQuery didn't answer in time. Try again."
    return "auth", f"BigQuery request failed ({name})."


def query_error_message(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    reason = _error_reason(exc)
    if isinstance(exc, TimeoutError) or reason in ("timeout", "jobTimeout"):
        return "The query took too long and was cancelled. Narrow it with filters."
    if reason == "bytesBilledLimitExceeded":
        return "The query would scan more data than this source allows. Add filters."
    if code == 400 and getattr(exc, "message", None):
        return f"Database error: {exc.message}"[:500]  # type: ignore[attr-defined]
    if code in (401, 403):
        return "The service account isn't allowed to run this query."
    return f"Query failed ({type(exc).__name__})."


def restore_case(sql: str, datasets: dict[str, str], tables: dict[str, dict[str, str]]) -> str:
    """The validator lowercases identifiers; BigQuery dataset/table names are case-sensitive.
    Map `ds`.`tbl` back to their real spelling (unknown names are left as they are)."""
    tree = parse_one(sql, read="bigquery")
    for table in tree.find_all(exp.Table):
        ds_lower = table.db.lower()
        real_ds = datasets.get(ds_lower)
        if not real_ds:
            continue
        real_t = tables.get(ds_lower, {}).get(table.name.lower())
        table.set("db", exp.to_identifier(real_ds, quoted=True))
        if real_t:
            table.set("this", exp.to_identifier(real_t, quoted=True))
    return tree.sql(dialect="bigquery")


class BigQueryEngine(SqlQueryEngine):
    key = "bigquery"
    config_model = BigQueryConfig
    secret_model = BigQuerySecret
    profiles: ClassVar[frozenset[str]] = frozenset()

    # ------------------------------------------------------------ plumbing

    def _client(self, ctx: SourceContext) -> Any:
        factory: ClientFactory = ctx.extras.get("bigquery_client_factory") or _default_client
        try:
            return factory(ctx)
        except Exception as exc:
            stage, message = classify_error(exc)
            raise ConnectorError(scrub(ctx, message), stage=stage) from None

    async def _thread(self, ctx: SourceContext, fn: Callable[[], Any], extra: float = 10) -> Any:
        return await asyncio.wait_for(
            asyncio.to_thread(fn), timeout=ctx.settings.query_timeout_seconds + extra
        )

    @staticmethod
    async def _close(client: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(client.close)

    def _job_config(self, ctx: SourceContext, *, dry_run: bool) -> Any:
        from google.cloud import bigquery

        cfg, _ = _cfg(ctx)
        job = bigquery.QueryJobConfig(
            dry_run=dry_run,
            use_query_cache=False if dry_run else cfg.use_query_cache,
            use_legacy_sql=False,
            maximum_bytes_billed=cfg.maximum_bytes_billed,
            labels={"source": "persyst"},
        )
        if not dry_run:
            job.job_timeout_ms = int(ctx.settings.query_timeout_seconds * 1000)
        return job

    # ------------------------------------------------------------ discovery

    def _list_datasets(self, client: Any, cfg: BigQueryConfig) -> list[str]:
        names = [
            str(d.dataset_id)
            for d in client.list_datasets(project=cfg.project_id, max_results=MAX_DATASETS)
        ]
        if cfg.datasets:
            wanted = set(cfg.datasets)
            names = [n for n in names if n in wanted]
        return sorted(names)

    def _discover(self, client: Any, cfg: BigQueryConfig, limit: int) -> SchemaSnapshot:
        objects: list[ObjectInfo] = []
        truncated = False
        for ds in self._list_datasets(client, cfg):
            for item in client.list_tables(f"{cfg.project_id}.{ds}", max_results=limit + 1):
                if len(objects) >= limit:
                    truncated = True
                    break
                table = client.get_table(item.reference)
                kind = "view" if "VIEW" in str(table.table_type or "").upper() else "table"
                objects.append(
                    ObjectInfo(
                        path=f"{ds}.{table.table_id}",
                        kind=kind,
                        name=str(table.table_id),
                        namespace=ds,
                        columns=map_columns(table.schema or ()),
                        row_estimate=int(table.num_rows) if table.num_rows is not None else None,
                        description=(str(table.description)[:500] if table.description else None),
                    )
                )
            if truncated:
                break
        return SchemaSnapshot(objects=objects, truncated=truncated)

    def _write_permissions(self, client: Any, cfg: BigQueryConfig, sample: str | None) -> list[str]:
        if sample is None:
            return []
        result = client.test_iam_permissions(f"{cfg.project_id}.{sample}", list(WRITE_PERMISSIONS))
        granted = result.get("permissions", []) if isinstance(result, dict) else []
        return [f"{p} on {sample}" for p in granted]

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        cfg, _ = _cfg(ctx)
        rec = StageRecorder(STAGES)
        current = "auth"
        client = None
        try:
            client = self._client(ctx)
            await self._thread(ctx, lambda: self._list_datasets(client, cfg))
            _, secret = _cfg(ctx)
            rec.passed("auth", f"as {secret.info()['client_email']}")

            current = "jobs"
            dry = self._job_config(ctx, dry_run=True)
            await self._thread(ctx, lambda: client.query("SELECT 1", job_config=dry))
            rec.passed("jobs")

            current = "metadata"
            snapshot: SchemaSnapshot = await self._thread(
                ctx, lambda: self._discover(client, cfg, MAX_OBJECTS), extra=60
            )
            current = "privileges"
            sample = snapshot.objects[0].path if snapshot.objects else None
            findings = await self._thread(ctx, lambda: self._write_permissions(client, cfg, sample))
            if sample is None:
                rec.warn("privileges", "No tables to check permissions on.")
            elif findings:
                rec.warn(
                    "privileges",
                    "This service account can change data ("
                    + "; ".join(findings[:3])
                    + "). Persyst only reads, but BigQuery Data Viewer is strongly recommended.",
                )
            else:
                rec.passed("privileges", "Read-only")
            count = len(snapshot.objects)
            if count:
                rec.passed(
                    "metadata", f"{count}{'+' if snapshot.truncated else ''} tables and views"
                )
            else:
                rec.warn("metadata", "No tables are visible to this service account.")
        except ConnectorError as exc:
            rec.fail(exc.stage if exc.stage in _ORDER else current, str(exc))
        except Exception as exc:
            _, message = classify_error(exc)
            rec.fail(current, scrub(ctx, message))
        finally:
            if client is not None:
                await self._close(client)
        report = rec.report()
        return report

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        cfg, _ = _cfg(ctx)
        client = self._client(ctx)
        try:
            result: SchemaSnapshot = await self._thread(
                ctx, lambda: self._discover(client, cfg, MAX_OBJECTS), extra=120
            )
            return result
        except Exception as exc:
            _, message = classify_error(exc)
            raise ConnectorError(scrub(ctx, f"Schema discovery failed: {message}")) from None
        finally:
            await self._close(client)

    # ------------------------------------------------------------ querying

    def dialect(self, ctx: SourceContext) -> str:
        return "bigquery"

    def default_namespace(self, ctx: SourceContext) -> str:
        cfg, _ = _cfg(ctx)
        return cfg.default_dataset or ""

    def _case_maps(
        self, ctx: SourceContext, client: Any, wanted: set[str]
    ) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        cfg, _ = _cfg(ctx)
        key = (str(ctx.tenant_id), str(ctx.source_id))  # cache keyed by tenant (invariant 10)
        now = time.monotonic()
        cached = _case_cache.get(key)
        if cached and cached[0] > now and wanted <= set(cached[2]):
            return cached[1], cached[2]
        datasets = {d.lower(): d for d in self._list_datasets(client, cfg)}
        tables: dict[str, dict[str, str]] = dict(cached[2]) if cached and cached[0] > now else {}
        for ds_lower in wanted:
            real = datasets.get(ds_lower)
            if real and ds_lower not in tables:
                tables[ds_lower] = {
                    str(t.table_id).lower(): str(t.table_id)
                    for t in client.list_tables(f"{cfg.project_id}.{real}", max_results=5000)
                }
        _case_cache[key] = (now + CASE_CACHE_TTL, datasets, tables)
        return datasets, tables

    def _execute(
        self, ctx: SourceContext, client: Any, sql: str, max_rows: int
    ) -> tuple[list[tuple[str, str | None]], list[Any]]:
        cfg, _ = _cfg(ctx)
        wanted = {t.db.lower() for t in parse_one(sql, read="bigquery").find_all(exp.Table) if t.db}
        if wanted:
            datasets, tables = self._case_maps(ctx, client, wanted)
            sql = restore_case(sql, datasets, tables)

        timeout = ctx.settings.query_timeout_seconds
        dry = client.query(sql, job_config=self._job_config(ctx, dry_run=True), timeout=timeout)
        statement = str(getattr(dry, "statement_type", "") or "SELECT").upper()
        if statement != "SELECT":
            raise ConnectorError("Only SELECT queries can run.", stage="query")
        scanned = int(dry.total_bytes_processed or 0)
        if scanned > cfg.maximum_bytes_billed:
            raise ConnectorError(
                f"This query would scan {_gb(scanned)}, over this source's limit of "
                f"{_gb(cfg.maximum_bytes_billed)}. Add filters (e.g. on the partition date) or "
                "select fewer columns.",
                stage="query",
            )
        job = client.query(sql, job_config=self._job_config(ctx, dry_run=False), timeout=timeout)
        rows = job.result(timeout=timeout, max_results=max_rows + 1)
        columns: list[tuple[str, str | None]] = [
            (str(f.name), type_label(f)) for f in (rows.schema or ())
        ]
        names = [c[0] for c in columns]
        values = [[row[n] for n in names] for row in rows]
        return columns, values

    async def run_query(self, ctx: SourceContext, sql: str, max_rows: int) -> QueryResult:
        """Execute an already-validated SELECT. Raises ConnectorError with a safe message."""
        client = self._client(ctx)
        started = time.perf_counter()
        try:
            columns, rows = await self._thread(
                ctx, lambda: self._execute(ctx, client, sql, max_rows), extra=15
            )
        except ConnectorError as exc:
            raise ConnectorError(scrub(ctx, str(exc)), stage="query") from None
        except Exception as exc:
            raise ConnectorError(scrub(ctx, query_error_message(exc)), stage="query") from None
        finally:
            await self._close(client)
        return QueryResult(
            columns=[ResultColumn(name=name, type=type_) for name, type_ in columns],
            rows=[[to_jsonable(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
