"""Snowflake engine with a fake connector (no Snowflake account here)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from app.connectors.engines.snowflake import engine as sf_engine
from app.connectors.engines.snowflake.engine import SnowflakeEngine, parse_grants
from app.connectors.engines.snowflake.models import SnowflakeConfig, SnowflakeSecret
from app.connectors.guards.network import BlockedTarget, ResolvedTarget
from app.connectors.guards.sql_validator import SqlPolicy, SqlRejected, validate_sql
from app.connectors.sdk import ConnectorError, SourceContext, StageStatus
from app.core.config import Settings
from tests.conftest import TEST_MASTER_KEY

PASSWORD = "Sn0wflake-pa55word!"


def make_settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        database_url="postgresql+asyncpg://unused/unused",
        jwt_secret="test-secret-" + "x" * 40,  # type: ignore[arg-type]
        master_key=TEST_MASTER_KEY,  # type: ignore[arg-type]
        connector_allow_private_hosts=False,
        query_timeout_seconds=7,
    )


def pem_key(passphrase: bytes | None = None) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    enc: serialization.KeySerializationEncryption = (
        serialization.BestAvailableEncryption(passphrase)
        if passphrase
        else serialization.NoEncryption()
    )
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc
    ).decode()


# ---------------------------------------------------------------- fake connector


class FakeError(Exception):
    def __init__(self, msg: str, errno: int) -> None:
        super().__init__(msg)
        self.msg = msg
        self.errno = errno


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.description: list[tuple[Any, ...]] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None, **kw: Any) -> FakeCursor:
        self.conn.executed.append((sql, params, kw))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise self.conn.fail_exc or FakeError("boom", 1)
        upper = sql.upper()
        if upper.startswith("ALTER SESSION"):
            self.description, self._rows = [("status",)], [("ok",)]
        elif upper.startswith("SHOW GRANTS"):
            self.description = [("created_on",), ("privilege",), ("granted_on",), ("name",)]
            self._rows = self.conn.grants
        elif "CURRENT_ROLE" in upper:
            self.description, self._rows = [("r",)], [("PERSYST_READER",)]
        elif "INFORMATION_SCHEMA.TABLES" in upper:
            self.description = [
                ("TABLE_SCHEMA",),
                ("TABLE_NAME",),
                ("TABLE_TYPE",),
                ("ROW_COUNT",),
                ("COMMENT",),
            ]
            self._rows = [
                ("PUBLIC", "ORDERS", "BASE TABLE", 1200, "All orders"),
                ("SALES", "V_REVENUE", "VIEW", None, None),
            ]
        elif "INFORMATION_SCHEMA.COLUMNS" in upper:
            self.description = [
                ("TABLE_SCHEMA",),
                ("TABLE_NAME",),
                ("COLUMN_NAME",),
                ("DATA_TYPE",),
                ("IS_NULLABLE",),
            ]
            self._rows = [
                ("PUBLIC", "ORDERS", "ID", "NUMBER", "NO"),
                ("PUBLIC", "ORDERS", "TOTAL", "NUMBER", "YES"),
                ("SALES", "V_REVENUE", "DAY", "DATE", "YES"),
            ]
        else:
            self.description = [("ID", 0), ("TOTAL", 0)]
            self._rows = [(i, i * 10) for i in range(5)]
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchmany(self, n: int) -> list[tuple[Any, ...]]:
        return self._rows[:n]

    def close(self) -> None:
        pass


class FakeConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any, dict[str, Any]]] = []
        self.grants: list[tuple[Any, ...]] = [
            ("t", "USAGE", "WAREHOUSE", "PERSYST_WH"),
            ("t", "SELECT", "TABLE", "ANALYTICS.PUBLIC.ORDERS"),
        ]
        self.fail_on: str | None = None
        self.fail_exc: Exception | None = None
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        self.closed = True


class Connector:
    def __init__(self, conn: FakeConn | None = None, error: Exception | None = None) -> None:
        self.conn = conn or FakeConn()
        self.error = error
        self.kwargs: dict[str, Any] = {}

    def __call__(self, **kwargs: Any) -> FakeConn:
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.conn


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    async def fake_resolve(host: str, port: int, **kw: Any) -> ResolvedTarget:
        seen.append(host)
        if "evil" in host:
            raise BlockedTarget("169.254.169.254 is a private or reserved address")
        return ResolvedTarget(host=host, port=port, addresses=("203.0.113.7",))

    monkeypatch.setattr(sf_engine, "resolve_target", fake_resolve)
    return seen


def make_ctx(
    connector: Connector,
    *,
    auth: str = "password",
    secret: dict[str, Any] | None = None,
    **cfg: Any,
) -> SourceContext:
    config = SnowflakeConfig(
        account=cfg.pop("account", "acme-analytics"),
        warehouse="persyst_wh",
        database="analytics",
        username="PERSYST_SVC",
        role=cfg.pop("role", "persyst_reader"),
        auth_method=auth,  # type: ignore[arg-type]
        **cfg,
    )
    return SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=config,
        secret=SnowflakeSecret(**(secret if secret is not None else {"password": PASSWORD})),
        settings=make_settings(),
        extras={"snowflake_connect": connector},
    )


# ---------------------------------------------------------------- config / SSRF


@pytest.mark.parametrize(
    "account", ["acme-analytics", "xy12345", "xy12345.us-east-2.aws", "ACME_Analytics"]
)
def test_valid_accounts(account: str) -> None:
    cfg = SnowflakeConfig(account=account, warehouse="w", database="d", username="u")
    assert cfg.account == account.lower()


@pytest.mark.parametrize(
    "account",
    [
        "https://acme.snowflakecomputing.com",
        "acme.snowflakecomputing.com",
        "acme.privatelink",
        "acme.us-east-1.privatelink",
        "169.254.169.254",
        "evil.com/x",
        "acme@evil.com",
        "acme..x",
        "a.b.c.d",
        "-acme",
        "acme:443",
        "acme analytics",
        "",
    ],
)
def test_bad_accounts_rejected(account: str) -> None:
    with pytest.raises(ValidationError):
        SnowflakeConfig(account=account, warehouse="w", database="d", username="u")


def test_ip_like_account_is_never_a_raw_host() -> None:
    # Even dotted numeric input ends up under snowflakecomputing.com.
    cfg = SnowflakeConfig(account="1.2.3", warehouse="w", database="d", username="u")
    assert sf_engine.snowflake_host(cfg.account) == "1.2.3.snowflakecomputing.com"


@pytest.mark.parametrize("field", ["warehouse", "database", "schema_name", "role"])
def test_identifiers_are_strict(field: str) -> None:
    base = {"account": "acme", "warehouse": "w", "database": "d", "username": "u"}
    base[field] = 'x"; DROP TABLE t; --'
    with pytest.raises(ValidationError):
        SnowflakeConfig(**base)


def test_private_key_must_be_pkcs8_and_never_echoed() -> None:
    junk = "-----BEGIN RSA PRIVATE KEY-----\nTOPSECRETMATERIAL\n-----END RSA PRIVATE KEY-----"
    with pytest.raises(ValidationError) as info:
        SnowflakeSecret(private_key=junk)
    assert "TOPSECRETMATERIAL" not in str(info.value)


async def test_host_derived_from_account_and_checked(public_dns: list[str]) -> None:
    connector = Connector()
    ctx = make_ctx(connector, account="acme_data.us-east-2.aws")
    await SnowflakeEngine().run_query(ctx, 'SELECT "ID" FROM "PUBLIC"."ORDERS" LIMIT 6', 5)
    assert public_dns == ["acme-data.us-east-2.aws.snowflakecomputing.com"]
    assert connector.kwargs["host"] == "acme-data.us-east-2.aws.snowflakecomputing.com"
    assert connector.kwargs["port"] == 443 and connector.kwargs["protocol"] == "https"


async def test_blocked_resolution_never_connects() -> None:
    connector = Connector()
    ctx = make_ctx(connector, account="evil")
    with pytest.raises(ConnectorError) as info:
        await SnowflakeEngine().discover(ctx)
    assert info.value.stage == "network"
    assert connector.kwargs == {}


# ---------------------------------------------------------------- session safety


async def test_session_timeout_and_query_tag_applied() -> None:
    connector = Connector()
    ctx = make_ctx(connector)
    result = await SnowflakeEngine().run_query(ctx, 'SELECT "ID", "TOTAL" FROM T LIMIT 4', 3)
    first = connector.conn.executed[0][0]
    assert "STATEMENT_TIMEOUT_IN_SECONDS = 7" in first and "QUERY_TAG = 'persyst'" in first
    assert connector.kwargs["query_tag"] == "persyst"
    assert connector.kwargs["client_session_keep_alive"] is False
    assert connector.kwargs["role"] == "PERSYST_READER"
    assert connector.kwargs["warehouse"] == "PERSYST_WH"
    # One statement only, and the row cap is honoured.
    assert connector.conn.executed[1][2] == {"num_statements": 1}
    assert [c.name for c in result.columns] == ["ID", "TOTAL"]
    assert len(result.rows) == 3 and result.truncated
    assert connector.conn.closed


async def test_key_pair_auth_loads_key() -> None:
    connector = Connector()
    key = pem_key(b"pass-phrase")
    ctx = make_ctx(
        connector,
        auth="key_pair",
        secret={"private_key": key, "private_key_passphrase": "pass-phrase"},
    )
    await SnowflakeEngine().run_query(ctx, "SELECT 1", 5)
    assert connector.kwargs["authenticator"] == "SNOWFLAKE_JWT"
    assert "password" not in connector.kwargs
    assert hasattr(connector.kwargs["private_key"], "private_bytes")


async def test_wrong_passphrase_is_safe_error() -> None:
    key = pem_key(b"right-one")
    ctx = make_ctx(
        Connector(),
        auth="key_pair",
        secret={"private_key": key, "private_key_passphrase": "wrong-one"},
    )
    with pytest.raises(ConnectorError) as info:
        await SnowflakeEngine().run_query(ctx, "SELECT 1", 5)
    assert info.value.stage == "auth"
    assert "PRIVATE KEY" not in str(info.value) and "wrong-one" not in str(info.value)


async def test_missing_key_for_key_pair() -> None:
    ctx = make_ctx(Connector(), auth="key_pair", secret={})
    with pytest.raises(ConnectorError, match="private key"):
        await SnowflakeEngine().run_query(ctx, "SELECT 1", 5)


# ---------------------------------------------------------------- errors never leak secrets


async def test_auth_error_mapped_without_secret() -> None:
    error = FakeError(f"Incorrect username or password was specified. pw={PASSWORD}", 250001)
    ctx = make_ctx(Connector(error=error))
    report = await SnowflakeEngine().test_connection(ctx)
    failure = report.first_failure
    assert failure is not None and failure.key == "auth"
    assert PASSWORD not in failure.detail  # type: ignore[operator]
    assert report.stages[0].status == StageStatus.PASSED


async def test_query_error_scrubbed() -> None:
    conn = FakeConn()
    conn.fail_on = "FROM T"
    conn.fail_exc = FakeError(f"SQL compilation error: invalid identifier '{PASSWORD}'", 904)
    ctx = make_ctx(Connector(conn))
    with pytest.raises(ConnectorError) as info:
        await SnowflakeEngine().run_query(ctx, "SELECT X FROM T", 5)
    assert "SQL compilation error" in str(info.value)
    assert PASSWORD not in str(info.value)
    assert conn.closed


async def test_query_timeout_message() -> None:
    conn = FakeConn()
    conn.fail_on = "FROM T"
    conn.fail_exc = FakeError("Statement reached its statement or warehouse timeout", 630)
    with pytest.raises(ConnectorError, match="too long"):
        await SnowflakeEngine().run_query(make_ctx(Connector(conn)), "SELECT X FROM T", 5)


# ---------------------------------------------------------------- privileges + discovery


def test_grant_parsing() -> None:
    rows = [
        {"privilege": "USAGE", "granted_on": "WAREHOUSE", "name": "WH"},
        {"privilege": "SELECT", "granted_on": "TABLE", "name": "DB.S.T"},
        {"privilege": "INSERT", "granted_on": "TABLE", "name": "DB.S.T"},
        {"privilege": "OWNERSHIP", "granted_on": "SCHEMA", "name": "DB.S"},
        {"privilege": "CREATE TABLE", "granted_on": "SCHEMA", "name": "DB.S"},
        {"privilege": "USAGE", "granted_on": "ROLE", "name": "SYSADMIN"},
        {"privilege": "USAGE", "granted_on": "ROLE", "name": "ANALYST"},
    ]
    findings = parse_grants(rows)
    assert findings == [
        "INSERT on table DB.S.T",
        "OWNERSHIP on schema DB.S",
        "CREATE TABLE on schema DB.S",
        "inherits SYSADMIN",
    ]


async def test_connection_report_read_only() -> None:
    connector = Connector()
    report = await SnowflakeEngine().test_connection(make_ctx(connector))
    assert [s.status for s in report.stages] == [StageStatus.PASSED] * 4
    assert any('SHOW GRANTS TO ROLE "PERSYST_READER"' in q for q, _, _ in connector.conn.executed)


async def test_connection_warns_on_write_grants() -> None:
    connector = Connector()
    connector.conn.grants.append(("t", "OWNERSHIP", "TABLE", "ANALYTICS.PUBLIC.ORDERS"))
    report = await SnowflakeEngine().test_connection(make_ctx(connector))
    priv = next(s for s in report.stages if s.key == "privileges")
    assert priv.status == StageStatus.WARNING and "OWNERSHIP" in (priv.detail or "")


async def test_admin_role_warns() -> None:
    report = await SnowflakeEngine().test_connection(make_ctx(Connector(), role="ACCOUNTADMIN"))
    priv = next(s for s in report.stages if s.key == "privileges")
    assert priv.status == StageStatus.WARNING


async def test_discovery_mapping_and_schema_filter() -> None:
    connector = Connector()
    snap = await SnowflakeEngine().discover(make_ctx(connector, schemas=["public", "sales"]))
    by = snap.by_path()
    assert set(by) == {"PUBLIC.ORDERS", "SALES.V_REVENUE"}
    orders = by["PUBLIC.ORDERS"]
    assert orders.kind == "table" and orders.row_estimate == 1200
    assert orders.description == "All orders"
    assert [(c.name, c.nullable) for c in orders.columns] == [("ID", False), ("TOTAL", True)]
    assert by["SALES.V_REVENUE"].kind == "view"
    sql, params, _ = next(e for e in connector.conn.executed if "TABLES" in e[0].upper())
    assert "IN (%s, %s)" in sql and params[:2] == ("PUBLIC", "SALES")


# ---------------------------------------------------------------- validator (snowflake dialect)

POLICY = SqlPolicy(
    dialect="snowflake",
    default_namespace="public",  # chat lowercases SnowflakeEngine.default_namespace
    tables={"public.orders": ("id", "total"), "sales.v_revenue": ("day",)},
    max_rows=100,
)


def test_engine_namespace_lines_up_with_discovery() -> None:
    ctx = make_ctx(Connector())
    engine = SnowflakeEngine()
    assert engine.dialect(ctx) == "snowflake"
    assert engine.default_namespace(ctx) == "PUBLIC"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "select id, total from orders",
            'SELECT "ORDERS"."ID" AS "ID", "ORDERS"."TOTAL" AS "TOTAL" '
            'FROM "PUBLIC"."ORDERS" AS "ORDERS" LIMIT 101',
        ),
        ("select day from sales.v_revenue limit 5000", "LIMIT 101"),
        ("select count(*) from orders limit 10", "LIMIT 10"),
        ("select id from orders qualify row_number() over (order by id) = 1", "QUALIFY"),
    ],
)
def test_snowflake_validator_accepts(sql: str, expected: str) -> None:
    assert expected in validate_sql(sql, POLICY).sql


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("select id from analytics.public.orders", "cross_database"),
        ("select id from snowflake.account_usage.query_history", "cross_database"),
        ("select system$wait(10) from orders", "function_not_allowed"),
        ("select SYSTEM$PIPE_STATUS('p') from orders", "function_not_allowed"),
        ("select get_ddl('table', 'orders') from orders", "function_not_allowed"),
        ("select * from table(result_scan(last_query_id()))", None),
        ("select ml.predict(id) from orders", "function_not_allowed"),
        ("select secret_col from orders", "unknown_column"),
        ("select id from public.customers", "table_not_allowed"),
        ("delete from orders", None),
        ("select 1; drop table orders", "multiple_statements"),
        ("create table x as select id from orders", None),
        ("copy into @stage from orders", None),
    ],
)
def test_snowflake_validator_rejects(sql: str, code: str | None) -> None:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, POLICY)
    if code:
        assert info.value.code == code
