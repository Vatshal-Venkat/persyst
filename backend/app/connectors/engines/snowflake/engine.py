"""Snowflake engine: validated, read-only SQL against one database.

The connector is synchronous, so every call runs in a worker thread under an asyncio timeout.
Safety layers beneath the SQL validator:
  * the host is derived from a strictly validated account identifier and resolved + checked
    against the SSRF deny list before connecting;
  * a session STATEMENT_TIMEOUT_IN_SECONDS and QUERY_TAG are set on every connection;
  * a read-only role is recommended, and the connection test warns on write/ownership grants
    (SHOW GRANTS TO ROLE).
Snowflake has no read-only transaction mode; the validator (single SELECT, allowlisted
tables) plus the role are what keep this read-only.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any, ClassVar

from app.connectors.engines.snowflake.models import (
    SnowflakeConfig,
    SnowflakeSecret,
    snowflake_host,
)
from app.connectors.guards.network import (
    BlockedTarget,
    UnresolvableTarget,
    denied_networks,
    resolve_target,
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

MAX_OBJECTS = 2000
QUERY_TAG = "persyst"
STAGES = [
    ("network", "Account reachable"),
    ("auth", "Signed in"),
    ("privileges", "Read-only access"),
    ("metadata", "Tables visible"),
]
_ORDER = [key for key, _ in STAGES]

# Privileges (from SHOW GRANTS TO ROLE) that let the role change data or objects.
_WRITE_PRIVS = frozenset(
    {
        "OWNERSHIP",
        "ALL",
        "ALL PRIVILEGES",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "MODIFY",
        "REBUILD",
        "EVOLVE SCHEMA",
        "APPLY",
        "MANAGE GRANTS",
        "EXECUTE TASK",
        "EXECUTE ALERT",
        "WRITE",
    }
)
_ADMIN_ROLES = frozenset({"ACCOUNTADMIN", "SYSADMIN", "SECURITYADMIN", "USERADMIN", "ORGADMIN"})

# Snowflake error numbers (errors.Error.errno).
_AUTH_ERRNOS = {250001, 390100, 390101, 390102, 390144, 390186, 390318, 394304, 394400}
_TIMEOUT_ERRNOS = {604, 630, 100038}

SnowflakeConnect = Callable[..., Any]


def parse_grants(rows: list[dict[str, Any]]) -> list[str]:
    """Findings for grants that allow changing data, from SHOW GRANTS TO ROLE rows."""
    findings: list[str] = []
    for row in rows:
        priv = str(row.get("privilege") or "").upper().strip()
        on = str(row.get("granted_on") or "").upper().strip()
        name = str(row.get("name") or "")
        if on == "ROLE" and priv == "USAGE" and name.upper().strip('"') in _ADMIN_ROLES:
            findings.append(f"inherits {name.upper()}")
        elif priv in _WRITE_PRIVS or priv.startswith("CREATE "):
            findings.append(f"{priv} on {on.lower()} {name}".strip())
    return findings


def _connect_fn(ctx: SourceContext) -> SnowflakeConnect:
    override = ctx.extras.get("snowflake_connect")
    if override is not None:
        return override  # type: ignore[no-any-return]
    import snowflake.connector  # heavy import; only when actually connecting

    return snowflake.connector.connect


def _load_private_key(secret: SnowflakeSecret) -> Any:
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    assert secret.private_key is not None  # noqa: S101
    passphrase = secret.private_key_passphrase
    try:
        return load_pem_private_key(
            secret.private_key.get_secret_value().encode(),
            password=passphrase.get_secret_value().encode() if passphrase else None,
        )
    except (ValueError, TypeError):
        raise ConnectorError(
            "The private key couldn't be read. Check that it is a PKCS#8 PEM key and that the "
            "passphrase is right (leave it empty for an unencrypted key).",
            stage="auth",
        ) from None


def _rows_as_dicts(cur: Any) -> list[dict[str, Any]]:
    names = [str(d[0]).lower() for d in (cur.description or [])]
    return [dict(zip(names, row, strict=False)) for row in cur.fetchall()]


class SnowflakeEngine(SqlQueryEngine):
    key = "snowflake"
    config_model = SnowflakeConfig
    secret_model = SnowflakeSecret

    @staticmethod
    def _cfg(ctx: SourceContext) -> tuple[SnowflakeConfig, SnowflakeSecret]:
        cfg, secret = ctx.config, ctx.secret
        assert isinstance(cfg, SnowflakeConfig) and isinstance(secret, SnowflakeSecret)  # noqa: S101
        return cfg, secret

    # ------------------------------------------------------------ connecting

    async def _check_host(self, ctx: SourceContext) -> str:
        cfg, _ = self._cfg(ctx)
        host = snowflake_host(cfg.account)
        try:
            await resolve_target(
                host,
                443,
                allow_private=ctx.settings.connector_allow_private_hosts,
                extra_denied=denied_networks(ctx.settings.connector_denied_cidrs),
                dns_timeout=ctx.settings.connector_timeout_seconds,
            )
        except BlockedTarget as exc:
            raise ConnectorError(
                f"Blocked: {exc}. Persyst only connects to public addresses "
                "(PrivateLink accounts aren't supported).",
                stage="network",
            ) from None
        except UnresolvableTarget:
            raise ConnectorError(
                f"Couldn't find the Snowflake account '{cfg.account}'. Check the account "
                "identifier.",
                stage="network",
            ) from None
        return host

    def _connect_kwargs(self, ctx: SourceContext, host: str) -> dict[str, Any]:
        cfg, secret = self._cfg(ctx)
        timeout = max(int(ctx.settings.connector_timeout_seconds), 5)
        kwargs: dict[str, Any] = {
            "account": cfg.account,
            "host": host,
            "port": 443,
            "protocol": "https",
            "user": cfg.username,
            "warehouse": cfg.warehouse,
            "database": cfg.database,
            "schema": cfg.schema_name,
            "application": "Persyst",
            "query_tag": QUERY_TAG,
            "login_timeout": timeout,
            "request_timeout": int(ctx.settings.query_timeout_seconds) + 10,
            "client_session_keep_alive": False,
            "client_store_temporary_credential": False,
            "autocommit": True,
            "validate_default_parameters": True,
        }
        if cfg.role:
            kwargs["role"] = cfg.role
        if cfg.auth_method == "key_pair":
            if secret.private_key is None:
                raise ConnectorError("Add the private key for key-pair sign-in.", stage="auth")
            kwargs["authenticator"] = "SNOWFLAKE_JWT"
            kwargs["private_key"] = _load_private_key(secret)
        else:
            if secret.password is None:
                raise ConnectorError("Add the password.", stage="auth")
            kwargs["password"] = secret.password.get_secret_value()
        return kwargs

    def _session_sql(self, ctx: SourceContext) -> str:
        seconds = max(int(ctx.settings.query_timeout_seconds), 1)
        return (
            f"ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = {seconds}, "
            f"STATEMENT_QUEUED_TIMEOUT_IN_SECONDS = {seconds}, "
            f"QUERY_TAG = '{QUERY_TAG}'"
        )

    async def _thread(self, ctx: SourceContext, fn: Callable[[], Any], extra: float = 5) -> Any:
        return await asyncio.wait_for(
            asyncio.to_thread(fn), timeout=ctx.settings.query_timeout_seconds + extra
        )

    async def _connect(self, ctx: SourceContext) -> Any:
        host = await self._check_host(ctx)
        kwargs = self._connect_kwargs(ctx, host)
        connect = _connect_fn(ctx)
        session_sql = self._session_sql(ctx)

        def _open() -> Any:
            conn = connect(**kwargs)
            try:
                cur = conn.cursor()
                cur.execute(session_sql)
                cur.close()
            except Exception:
                with contextlib.suppress(Exception):
                    conn.close()
                raise
            return conn

        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_open), timeout=ctx.settings.connector_timeout_seconds + 10
            )
        except ConnectorError:
            raise
        except Exception as exc:
            stage, message = self.classify_error(exc)
            raise ConnectorError(ctx.scrub(message), stage=stage) from None

    @staticmethod
    async def _close(conn: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(conn.close)

    @staticmethod
    def classify_error(exc: BaseException) -> tuple[str, str]:
        """Map a connect error to (stage, user-facing message). Never echoes driver text,
        which can contain the user or key material."""
        errno = getattr(exc, "errno", None)
        text = str(exc).lower()
        if errno in _AUTH_ERRNOS or "incorrect username or password" in text or "jwt" in text:
            return "auth", "Authentication failed. Check the username and password or key."
        if "role" in text and ("not exist" in text or "not authorized" in text):
            return "auth", "This user can't use that role."
        if "warehouse" in text:
            return "auth", "The warehouse doesn't exist or this role can't use it."
        if "database" in text and ("not exist" in text or "not authorized" in text):
            return "auth", "The database doesn't exist or this role can't use it."
        if isinstance(exc, (TimeoutError, OSError)) or "timed out" in text:
            return "network", "Couldn't reach Snowflake. Check the account identifier."
        return "network", f"Connection failed ({type(exc).__name__})."

    # ------------------------------------------------------------ test + discovery

    def _write_privileges(self, conn: Any, role: str | None) -> list[str]:
        cur = conn.cursor()
        try:
            if not role:
                cur.execute("SELECT CURRENT_ROLE()")
                row = cur.fetchone()
                role = str(row[0]) if row and row[0] else None
            if not role:
                return []
            if role.upper() in _ADMIN_ROLES:
                return [f"signed in with the {role.upper()} role"]
            # role is validated against IDENT_RE (config) or comes from CURRENT_ROLE().
            safe = role.replace('"', '""')
            cur.execute(f'SHOW GRANTS TO ROLE "{safe}"')
            return parse_grants(_rows_as_dicts(cur))
        finally:
            cur.close()

    def _discover(self, conn: Any, cfg: SnowflakeConfig, limit: int) -> SchemaSnapshot:
        cur = conn.cursor()
        try:
            where = "table_schema <> 'INFORMATION_SCHEMA'"
            params: list[Any] = []
            if cfg.schemas:
                where += " AND table_schema IN (" + ", ".join(["%s"] * len(cfg.schemas)) + ")"
                params.extend(cfg.schemas)
            # `where` is fixed text with %s placeholders; values are bound parameters.
            tables_sql = (
                "SELECT table_schema, table_name, table_type, row_count, comment "  # noqa: S608
                f"FROM information_schema.tables WHERE {where} "
                "ORDER BY table_schema, table_name LIMIT %s"
            )
            cur.execute(tables_sql, (*params, limit + 1))
            tables = _rows_as_dicts(cur)
            truncated = len(tables) > limit
            tables = tables[:limit]
            columns_sql = (
                "SELECT table_schema, table_name, column_name, data_type, is_nullable "  # noqa: S608
                f"FROM information_schema.columns WHERE {where} "
                "ORDER BY table_schema, table_name, ordinal_position"
            )
            cur.execute(columns_sql, tuple(params))
            columns: dict[tuple[str, str], list[ColumnInfo]] = {}
            for col in _rows_as_dicts(cur):
                columns.setdefault((col["table_schema"], col["table_name"]), []).append(
                    ColumnInfo(
                        name=str(col["column_name"]),
                        type=str(col["data_type"]),
                        nullable=str(col["is_nullable"]).upper() == "YES",
                    )
                )
        finally:
            cur.close()
        objects = [
            ObjectInfo(
                path=f"{t['table_schema']}.{t['table_name']}",
                kind="view" if "VIEW" in str(t["table_type"]).upper() else "table",
                name=str(t["table_name"]),
                namespace=str(t["table_schema"]),
                columns=columns.get((t["table_schema"], t["table_name"]), []),
                row_estimate=int(t["row_count"]) if t.get("row_count") is not None else None,
                description=(str(t["comment"])[:500] if t.get("comment") else None),
            )
            for t in tables
        ]
        return SchemaSnapshot(objects=objects, truncated=truncated)

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        cfg, _ = self._cfg(ctx)
        rec = StageRecorder(STAGES)
        try:
            host = await self._check_host(ctx)
            rec.passed("network", host)
            conn = await self._connect(ctx)
        except ConnectorError as exc:
            failed = exc.stage if exc.stage in _ORDER else "network"
            for key in _ORDER[: _ORDER.index(failed)]:
                rec.passed(key)
            rec.fail(failed, str(exc))
            return rec.report()
        rec.passed("auth", f"as {cfg.username}" + (f" ({cfg.role})" if cfg.role else ""))

        current = "privileges"
        try:
            findings = await self._thread(ctx, lambda: self._write_privileges(conn, cfg.role))
            if findings:
                rec.warn(
                    "privileges",
                    "This role can change data ("
                    + "; ".join(findings[:3])
                    + "). Persyst only reads, but a read-only role is strongly recommended.",
                )
            else:
                rec.passed("privileges", "Read-only")
            current = "metadata"
            snapshot = await self._thread(ctx, lambda: self._discover(conn, cfg, MAX_OBJECTS))
            count = len(snapshot.objects)
            if count:
                rec.passed(
                    "metadata", f"{count}{'+' if snapshot.truncated else ''} tables and views"
                )
            else:
                rec.warn("metadata", "No tables are visible to this role.")
        except Exception as exc:
            rec.fail(current, ctx.scrub(f"Couldn't read metadata ({type(exc).__name__})."))
        finally:
            await self._close(conn)
        return rec.report()

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        cfg, _ = self._cfg(ctx)
        conn = await self._connect(ctx)
        try:
            result: SchemaSnapshot = await self._thread(
                ctx, lambda: self._discover(conn, cfg, MAX_OBJECTS), extra=30
            )
            return result
        except Exception as exc:
            raise ConnectorError(
                ctx.scrub(f"Schema discovery failed ({type(exc).__name__}).")
            ) from None
        finally:
            await self._close(conn)

    # ------------------------------------------------------------ querying

    def dialect(self, ctx: SourceContext) -> str:
        return "snowflake"

    def default_namespace(self, ctx: SourceContext) -> str:
        cfg, _ = self._cfg(ctx)
        return cfg.schema_name

    @staticmethod
    def query_error_message(exc: BaseException) -> str:
        errno = getattr(exc, "errno", None)
        text = str(exc)
        if errno in _TIMEOUT_ERRNOS or isinstance(exc, TimeoutError) or "timeout" in text.lower():
            return "The query took too long and was cancelled. Narrow it with filters."
        msg = getattr(exc, "raw_msg", None) or getattr(exc, "msg", None)
        if errno is not None and msg:
            return f"Database error: {msg}"[:500]
        return f"Query failed ({type(exc).__name__})."

    async def run_query(self, ctx: SourceContext, sql: str, max_rows: int) -> QueryResult:
        """Execute an already-validated SELECT. Raises ConnectorError with a safe message."""
        conn = await self._connect(ctx)
        started = time.perf_counter()

        def _run() -> tuple[list[tuple[str, str | None]], list[Any]]:
            cur = conn.cursor()
            try:
                cur.execute(sql, num_statements=1)
                cols: list[tuple[str, str | None]] = [
                    (str(d[0]), None) for d in (cur.description or [])
                ]
                return cols, list(cur.fetchmany(max_rows + 1))
            finally:
                cur.close()

        try:
            columns, rows = await self._thread(ctx, _run)
        except Exception as exc:
            raise ConnectorError(ctx.scrub(self.query_error_message(exc)), stage="query") from None
        finally:
            await self._close(conn)
        return QueryResult(
            columns=[ResultColumn(name=name, type=type_) for name, type_ in columns],
            rows=[[to_jsonable(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    profiles: ClassVar[frozenset[str]] = frozenset()
