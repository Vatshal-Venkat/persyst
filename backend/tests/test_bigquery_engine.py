"""BigQuery engine with a fake client (no Google account here)."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.cloud.bigquery import SchemaField
from pydantic import ValidationError

from app.connectors.engines.bigquery import engine as bq_engine
from app.connectors.engines.bigquery.engine import BigQueryEngine, map_columns, restore_case
from app.connectors.engines.bigquery.models import BigQueryConfig, BigQuerySecret
from app.connectors.guards.sql_validator import SqlPolicy, SqlRejected, validate_sql
from app.connectors.sdk import ConnectorError, SourceContext, StageStatus
from app.core.config import Settings
from tests.conftest import TEST_MASTER_KEY

GB = 1024**3


def make_settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        database_url="postgresql+asyncpg://unused/unused",
        jwt_secret="test-secret-" + "x" * 40,  # type: ignore[arg-type]
        master_key=TEST_MASTER_KEY,  # type: ignore[arg-type]
        query_timeout_seconds=9,
    )


_KEY = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    .decode()
)


def sa_info(**over: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "type": "service_account",
        "project_id": "acme-analytics",
        "private_key_id": "0123456789abcdef0123456789abcdef01234567",
        "private_key": _KEY,
        "client_email": "persyst-reader@acme-analytics.iam.gserviceaccount.com",
        "client_id": "1234567890",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/x",
        "universe_domain": "googleapis.com",
    }
    info.update(over)
    return {k: v for k, v in info.items() if v is not None}


# ---------------------------------------------------------------- fake client


class FakeRows(list[Any]):
    def __init__(self, rows: list[dict[str, Any]], schema: list[SchemaField]) -> None:
        super().__init__(rows)
        self.schema = schema


class FakeJob:
    def __init__(self, client: FakeClient, sql: str, config: Any) -> None:
        self.client = client
        self.sql = sql
        self.config = config
        self.statement_type = client.statement_type
        self.total_bytes_processed = client.bytes_scanned

    def result(self, timeout: float | None = None, max_results: int | None = None) -> FakeRows:
        self.client.result_args = {"timeout": timeout, "max_results": max_results}
        if self.client.query_error:
            raise self.client.query_error
        schema = [
            SchemaField("id", "INTEGER"),
            SchemaField("customer", "RECORD", fields=[SchemaField("name", "STRING")]),
        ]
        rows = [{"id": i, "customer": {"name": f"c{i}"}} for i in range(10)]
        return FakeRows(rows[: max_results or 10], schema)


class FakeClient:
    def __init__(self) -> None:
        self.jobs: list[FakeJob] = []
        self.bytes_scanned = 5 * 1024**2
        self.statement_type = "SELECT"
        self.query_error: Exception | None = None
        self.result_args: dict[str, Any] = {}
        self.iam_granted: list[str] = []
        self.closed = False
        self.tables = {
            "Sales": [
                SimpleNamespace(
                    table_id="Orders",
                    table_type="TABLE",
                    num_rows=1500,
                    description="Orders",
                    schema=[
                        SchemaField("id", "INTEGER", mode="REQUIRED"),
                        SchemaField(
                            "customer",
                            "RECORD",
                            fields=[
                                SchemaField("name", "STRING"),
                                SchemaField(
                                    "address", "RECORD", fields=[SchemaField("city", "STRING")]
                                ),
                            ],
                        ),
                        SchemaField("tags", "STRING", mode="REPEATED"),
                    ],
                ),
                SimpleNamespace(
                    table_id="daily_v",
                    table_type="VIEW",
                    num_rows=None,
                    description=None,
                    schema=[SchemaField("day", "DATE")],
                ),
            ],
            "scratch": [],
        }

    def list_datasets(self, project: str | None = None, max_results: int | None = None) -> Any:
        return [SimpleNamespace(dataset_id=d) for d in self.tables]

    def list_tables(self, dataset: str, max_results: int | None = None) -> Any:
        ds = dataset.split(".")[-1]
        return [
            SimpleNamespace(table_id=t.table_id, reference=f"{dataset}.{t.table_id}")
            for t in self.tables[ds]
        ][:max_results]

    def get_table(self, ref: str) -> Any:
        _, ds, name = ref.split(".")
        return next(t for t in self.tables[ds] if t.table_id == name)

    def query(self, sql: str, job_config: Any = None, timeout: float | None = None) -> FakeJob:
        job = FakeJob(self, sql, job_config)
        self.jobs.append(job)
        return job

    def test_iam_permissions(self, table: str, permissions: list[str]) -> dict[str, Any]:
        self.iam_table = table
        return {"permissions": [p for p in permissions if p in self.iam_granted]}

    def close(self) -> None:
        self.closed = True


def make_ctx(client: FakeClient | None = None, **cfg: Any) -> SourceContext:
    fake = client or FakeClient()
    return SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=BigQueryConfig(project_id="acme-analytics", **cfg),
        secret=BigQuerySecret(service_account_json=json.dumps(sa_info())),  # type: ignore[arg-type]
        settings=make_settings(),
        extras={"bigquery_client_factory": lambda ctx: fake},
    )


@pytest.fixture(autouse=True)
def clear_case_cache() -> None:
    bq_engine._case_cache.clear()


# ---------------------------------------------------------------- service account rules


def test_valid_service_account() -> None:
    BigQuerySecret(service_account_json=json.dumps(sa_info()))  # type: ignore[arg-type]
    BigQuerySecret(  # minimal key
        service_account_json=json.dumps(  # type: ignore[arg-type]
            {
                "type": "service_account",
                "private_key": _KEY,
                "client_email": "a@b.iam.gserviceaccount.com",
            }
        )
    )


@pytest.mark.parametrize(
    "info",
    [
        sa_info(type="external_account"),
        sa_info(type="authorized_user"),
        sa_info(type="impersonated_service_account"),
        sa_info(token_uri="https://evil.example/token"),
        sa_info(token_uri="http://169.254.169.254/token"),
        sa_info(universe_domain="evil.example"),
        sa_info(service_account_impersonation_url="https://evil.example/x"),
        sa_info(credential_source={"url": "http://169.254.169.254/"}),
        sa_info(auth_uri="https://evil.example/auth"),
        sa_info(client_x509_cert_url="https://evil.example/c"),
        sa_info(private_key="not a key"),
        sa_info(client_email=None),
    ],
)
def test_bad_service_accounts_rejected_without_leaking(info: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as exc:
        BigQuerySecret(service_account_json=json.dumps(info))  # type: ignore[arg-type]
    text = str(exc.value)
    assert "PRIVATE KEY" not in text and _KEY.splitlines()[1] not in text


def test_not_json_rejected() -> None:
    with pytest.raises(ValidationError):
        BigQuerySecret(service_account_json="hello")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "cfg",
    [
        {"project_id": "Acme"},
        {"project_id": "x"},
        {"project_id": "acme-analytics", "location": "us east"},
        {"project_id": "acme-analytics", "default_dataset": "a.b"},
        {"project_id": "acme-analytics", "datasets": ["x`; drop"]},
        {"project_id": "acme-analytics", "maximum_gb_billed": 0},
    ],
)
def test_bad_config_rejected(cfg: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        BigQueryConfig(**cfg)


def test_default_client_pins_google_endpoints() -> None:
    ctx = make_ctx()
    client = bq_engine._default_client(ctx)
    try:
        assert client._connection.API_BASE_URL == "https://bigquery.googleapis.com"
        assert client._credentials._token_uri == "https://oauth2.googleapis.com/token"
        assert client.project == "acme-analytics" and client.location == "US"
    finally:
        client.close()


def test_default_client_ignores_emulator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BIGQUERY_EMULATOR_HOST", "http://169.254.169.254")
    client = bq_engine._default_client(make_ctx())
    try:
        assert client._connection.API_BASE_URL == "https://bigquery.googleapis.com"
    finally:
        client.close()


# ---------------------------------------------------------------- cost + read-only


async def test_dry_run_then_capped_query() -> None:
    client = FakeClient()
    ctx = make_ctx(client, maximum_gb_billed=2, use_query_cache=False)
    result = await BigQueryEngine().run_query(ctx, "SELECT `id` FROM `sales`.`orders` LIMIT 4", 3)
    dry, real = client.jobs
    assert dry.config.dry_run is True and dry.config.use_query_cache is False
    assert real.config.dry_run is not True
    assert real.config.maximum_bytes_billed == 2 * GB
    assert int(real.config.job_timeout_ms) == 9000
    assert real.config.use_legacy_sql is False
    assert real.config.use_query_cache is False
    # Case restored from the real dataset/table names.
    assert "`Sales`.`Orders`" in real.sql
    assert client.result_args["max_results"] == 4
    assert [c.name for c in result.columns] == ["id", "customer"]
    assert result.columns[1].type == "RECORD<name STRING>"
    assert result.rows[0] == [0, {"name": "c0"}]
    assert len(result.rows) == 3 and result.truncated
    assert client.closed


async def test_over_budget_refused_before_running() -> None:
    client = FakeClient()
    client.bytes_scanned = 50 * GB
    ctx = make_ctx(client)  # default 10 GB
    with pytest.raises(ConnectorError, match=r"50\.00 GB.*10\.00 GB"):
        await BigQueryEngine().run_query(ctx, "SELECT `id` FROM `sales`.`orders`", 5)
    assert len(client.jobs) == 1 and client.jobs[0].config.dry_run is True


async def test_non_select_statement_refused() -> None:
    client = FakeClient()
    client.statement_type = "DELETE"
    with pytest.raises(ConnectorError, match="Only SELECT"):
        await BigQueryEngine().run_query(make_ctx(client), "SELECT 1", 5)
    assert len(client.jobs) == 1


async def test_query_error_scrubbed() -> None:
    from google.api_core.exceptions import BadRequest

    client = FakeClient()
    line = _KEY.splitlines()[1]
    client.query_error = BadRequest(f"Unrecognized name: foo {line}")
    with pytest.raises(ConnectorError) as info:
        await BigQueryEngine().run_query(make_ctx(client), "SELECT 1", 5)
    assert "Unrecognized name" in str(info.value)
    assert line not in str(info.value)


async def test_bytes_billed_error_mapped() -> None:
    from google.api_core.exceptions import BadRequest

    client = FakeClient()
    client.query_error = BadRequest("limit", errors=[{"reason": "bytesBilledLimitExceeded"}])
    with pytest.raises(ConnectorError, match="more data"):
        await BigQueryEngine().run_query(make_ctx(client), "SELECT 1", 5)


async def test_auth_failure_in_test_connection_is_safe() -> None:
    from google.auth.exceptions import RefreshError

    client = FakeClient()

    def broken(*a: Any, **k: Any) -> Any:
        raise RefreshError(f"invalid_grant {_KEY}")

    client.list_datasets = broken  # type: ignore[method-assign]
    report = await BigQueryEngine().test_connection(make_ctx(client))
    failure = report.first_failure
    assert failure is not None and failure.key == "auth"
    assert "PRIVATE KEY" not in (failure.detail or "")


# ---------------------------------------------------------------- test + discovery


async def test_connection_report_read_only() -> None:
    client = FakeClient()
    report = await BigQueryEngine().test_connection(make_ctx(client))
    assert [s.status for s in report.stages] == [StageStatus.PASSED] * 4
    assert client.jobs[0].sql == "SELECT 1" and client.jobs[0].config.dry_run is True
    assert client.iam_table == "acme-analytics.Sales.Orders"


async def test_connection_warns_when_writable() -> None:
    client = FakeClient()
    client.iam_granted = ["bigquery.tables.updateData"]
    report = await BigQueryEngine().test_connection(make_ctx(client))
    priv = next(s for s in report.stages if s.key == "privileges")
    assert priv.status == StageStatus.WARNING and "updateData" in (priv.detail or "")


async def test_discovery_mapping() -> None:
    snap = await BigQueryEngine().discover(make_ctx())
    by = snap.by_path()
    assert set(by) == {"Sales.Orders", "Sales.daily_v"}
    orders = by["Sales.Orders"]
    assert orders.namespace == "Sales" and orders.row_estimate == 1500
    assert [(c.name, c.type, c.nullable) for c in orders.columns] == [
        ("id", "INTEGER", False),
        ("customer", "RECORD<name STRING, address RECORD<city STRING>>", True),
        ("tags", "ARRAY<STRING>", True),
    ]
    assert by["Sales.daily_v"].kind == "view"


async def test_discovery_dataset_filter() -> None:
    snap = await BigQueryEngine().discover(make_ctx(datasets=["scratch"]))
    assert snap.objects == []


def test_map_columns_top_level_only() -> None:
    cols = map_columns([SchemaField("r", "RECORD", fields=[SchemaField("x", "INT64")])])
    assert [c.name for c in cols] == ["r"]


def test_restore_case() -> None:
    sql = "SELECT `orders`.`id` AS `id` FROM `sales`.`orders` AS `orders` LIMIT 11"
    out = restore_case(sql, {"sales": "Sales"}, {"sales": {"orders": "Orders"}})
    assert "FROM `Sales`.`Orders` AS `orders`" in out
    # Unknown datasets are left alone.
    assert restore_case(sql, {}, {}) == sql


# ---------------------------------------------------------------- validator (bigquery dialect)

POLICY = SqlPolicy(
    dialect="bigquery",
    default_namespace="sales",
    tables={"sales.orders": ("id", "customer", "tags"), "sales.daily_v": ("day",)},
    max_rows=100,
)


def test_engine_namespace_lines_up_with_discovery() -> None:
    ctx = make_ctx(default_dataset="Sales")
    assert BigQueryEngine().dialect(ctx) == "bigquery"
    assert BigQueryEngine().default_namespace(ctx) == "Sales"
    assert BigQueryEngine().default_namespace(make_ctx()) == ""


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select id from orders", "FROM `sales`.`orders` AS `orders` LIMIT 101"),
        ("select id from sales.orders limit 5000", "LIMIT 101"),
        ("select id from `sales.orders`", "LIMIT 101"),
        ("select customer from orders", "`orders`.`customer`"),
        # Sub-fields of a visible RECORD are reachable (exposure is per top-level column).
        ("select customer.name from orders", "`customer`.`name`"),
        ("select count(*) from orders limit 10", "LIMIT 10"),
        ("select id from orders for system_time as of current_timestamp()", "SYSTEM_TIME"),
    ],
)
def test_bigquery_validator_accepts(sql: str, expected: str) -> None:
    assert expected in validate_sql(sql, POLICY).sql


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("select id from `acme-analytics`.sales.orders", "cross_database"),
        ("select id from other_project.sales.orders", "cross_database"),
        ("select * from `region-us`.INFORMATION_SCHEMA.JOBS", "table_not_allowed"),
        ("select * from sales.orders_*", "table_not_allowed"),
        ("select external_query('conn', 'select 1') from orders", "function_not_allowed"),
        ("select * from external_query('conn', 'select 1')", "table_function"),
        ("select * from ml.predict(model sales.m, table sales.orders)", "table_function"),
        ("select secret.name from orders", "unknown_column"),
        ("select secret from orders", "unknown_column"),
        ("delete from sales.orders where true", None),
        ("insert into sales.orders (id) values (1)", None),
        ("select 1; select 2", "multiple_statements"),
    ],
)
def test_bigquery_validator_rejects(sql: str, code: str | None) -> None:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, POLICY)
    if code:
        assert info.value.code == code


def test_presets_shipped() -> None:
    from app.connectors.catalog import catalog

    entries = {e.id: e for e in catalog()}
    for pid, engine in (("bigquery", "bigquery"), ("snowflake", "snowflake")):
        entry = entries[pid]
        assert entry.status == "available" and entry.engine == engine
        assert entry.category == "warehouses"
        assert entry.config_schema and entry.secret_schema
    assert "service_account_json" in entries["bigquery"].secret_schema["properties"]  # type: ignore[index]
    assert "private_key" in entries["snowflake"].secret_schema["properties"]  # type: ignore[index]
