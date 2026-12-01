"""SQL Server driver logic that doesn't need a server (no SQL Server instance is available on
this machine; live tests would need one)."""

from __future__ import annotations

import contextlib
import datetime as dt
import ssl
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pytds import tds_base  # type: ignore[import-untyped]

from app.connectors.engines.sql import mssql
from app.connectors.engines.sql.engine import DRIVERS, SqlEngine
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.guards.network import ResolvedTarget
from app.connectors.sdk import ConnectorError, SourceContext

PASSWORD = "s3cret-Passw0rd!"
TARGET = ResolvedTarget(host="db.example.com", port=1433, addresses=("203.0.113.7",))


def _settings() -> Any:
    return SimpleNamespace(
        connector_timeout_seconds=5,
        query_timeout_seconds=10,
        connector_allow_private_hosts=False,
        connector_denied_cidrs=[],
        connector_require_tls=True,
    )


def _ctx(sslmode: str = "verify-full", host: str = "db.example.com", **cfg: Any) -> SourceContext:
    return SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=SqlConfig(
            host=host, port=1433, database="shop", username="reader", sslmode=sslmode, **cfg
        ),
        secret=SqlSecret(password=PASSWORD),  # type: ignore[arg-type]
        settings=_settings(),
        profile="mssql",
    )


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.description: list[tuple[str, ...]] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.executed.append((sql, params))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise self.conn.error or RuntimeError("boom")
        for key, (desc, rows) in self.conn.results.items():
            if key in sql:
                self.description = desc
                self._rows = list(rows)
                return
        self.description, self._rows = None, []

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchmany(self, n: int) -> list[tuple[Any, ...]]:
        return self._rows[:n]


class FakeConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.results: dict[str, tuple[list[tuple[str, ...]] | None, list[tuple[Any, ...]]]] = {}
        self.rollbacks = 0
        self.closed = False
        self.fail_on: str | None = None
        self.error: BaseException | None = None

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


class FakeSocket:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_pytds(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"conn": FakeConn(), "socket": FakeSocket()}

    def create_connection(address: tuple[str, int], timeout: float) -> FakeSocket:
        seen["address"], seen["timeout"] = address, timeout
        return seen["socket"]

    def connect(**kwargs: Any) -> FakeConn:
        seen["kwargs"] = kwargs
        seen["tls_context"] = mssql._TLS_CONTEXT.get()
        if "error" in seen:
            raise seen["error"]
        return seen["conn"]

    monkeypatch.setattr(mssql.socket, "create_connection", create_connection)
    monkeypatch.setattr(mssql.pytds, "connect", connect)
    return seen


# ------------------------------------------------------------------ connect


async def test_connects_to_pinned_ip_and_verifies_real_hostname(fake_pytds: dict[str, Any]) -> None:
    conn = await mssql.MsSqlDriver().connect(_ctx("verify-full"), TARGET)
    assert conn is fake_pytds["conn"]
    # Socket goes to the SSRF-vetted pinned IP; TLS/TDS use the real hostname.
    assert fake_pytds["address"] == ("203.0.113.7", 1433)
    kwargs = fake_pytds["kwargs"]
    assert kwargs["sock"] is fake_pytds["socket"]
    assert kwargs["dsn"] == "db.example.com"
    assert kwargs["database"] == "shop" and kwargs["user"] == "reader"
    assert kwargs["cafile"] == mssql._TLS_MARKER
    assert kwargs["autocommit"] is False
    assert kwargs["disable_connect_retry"] is True
    assert kwargs["timeout"] == 10 and kwargs["login_timeout"] == 5
    assert "readonly" not in kwargs  # read-only intent triggers AG routing (unchecked hosts)
    context = fake_pytds["tls_context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.maximum_version == ssl.TLSVersion.TLSv1_2


async def test_read_only_session_setup(fake_pytds: dict[str, Any]) -> None:
    conn = await mssql.MsSqlDriver().connect(_ctx(), TARGET)
    setup = conn.executed[0][0]
    assert "SET TRANSACTION ISOLATION LEVEL READ COMMITTED" in setup
    assert "SET LOCK_TIMEOUT 10000" in setup
    assert conn.rollbacks == 1


async def test_require_encrypts_without_verifying(fake_pytds: dict[str, Any]) -> None:
    await mssql.MsSqlDriver().connect(_ctx("require"), TARGET)
    context = fake_pytds["tls_context"]
    assert not context.check_hostname and context.verify_mode == ssl.CERT_NONE
    assert fake_pytds["kwargs"]["cafile"] == mssql._TLS_MARKER


async def test_disable_turns_tls_off(fake_pytds: dict[str, Any]) -> None:
    await mssql.MsSqlDriver().connect(_ctx("disable"), TARGET)
    assert fake_pytds["kwargs"]["cafile"] is None
    assert fake_pytds["tls_context"] is None


async def test_failed_login_closes_socket(fake_pytds: dict[str, Any]) -> None:
    fake_pytds["error"] = tds_base.LoginError("Login failed for user 'reader'.")
    with pytest.raises(tds_base.LoginError):
        await mssql.MsSqlDriver().connect(_ctx(), TARGET)
    assert fake_pytds["socket"].closed


async def test_named_instance_rejected(fake_pytds: dict[str, Any]) -> None:
    driver = mssql.MsSqlDriver()
    with pytest.raises(ValueError) as info:
        await driver.connect(_ctx(host="db.example.com\\SQLEXPRESS"), TARGET)
    assert "address" not in fake_pytds  # never connected
    assert driver.classify_error(info.value)[0] == "network"


def test_registered_and_dialect() -> None:
    driver = DRIVERS["mssql"]
    assert isinstance(driver, mssql.MsSqlDriver)
    assert driver.dialect == "tsql" and driver.default_namespace(_ctx()) == "dbo"
    assert "mssql" in SqlEngine.profiles


# ------------------------------------------------------------------ errors


def _db_error(cls: type[tds_base.DatabaseError], number: int, text: str) -> BaseException:
    exc = cls(text)
    exc.msg_no = number
    return exc


@pytest.mark.parametrize(
    ("exc", "stage"),
    [
        (_db_error(tds_base.LoginError, 18456, "Login failed"), "auth"),
        (_db_error(tds_base.OperationalError, 4060, "Cannot open database"), "auth"),
        (_db_error(tds_base.OperationalError, 18487, "Password expired"), "auth"),
        (ssl.SSLCertVerificationError("certificate verify failed"), "tls"),
        (tds_base.Error("You requested encryption but it is not supported by server"), "tls"),
        (ConnectionRefusedError(), "network"),
        (TimeoutError(), "network"),
        (tds_base.ClosedConnectionError(), "network"),
    ],
)
def test_error_classification(exc: BaseException, stage: str) -> None:
    assert mssql.MsSqlDriver().classify_error(exc)[0] == stage


def test_classified_messages_never_echo_server_text() -> None:
    exc = _db_error(tds_base.LoginError, 18456, f"Login failed for {PASSWORD}")
    assert PASSWORD not in mssql.MsSqlDriver().classify_error(exc)[1]


async def test_engine_scrubs_secrets_from_query_errors(
    monkeypatch: pytest.MonkeyPatch, fake_pytds: dict[str, Any]
) -> None:
    engine = SqlEngine()

    async def resolve(ctx: SourceContext) -> ResolvedTarget:
        return TARGET

    monkeypatch.setattr(engine, "_resolve", resolve)
    conn = fake_pytds["conn"]
    conn.fail_on = "FROM [dbo]"
    conn.error = _db_error(tds_base.OperationalError, 245, f"Conversion failed '{PASSWORD}'")
    with pytest.raises(ConnectorError) as info:
        await engine.run_query(_ctx(), "SELECT TOP 11 [a] FROM [dbo].[t] AS [t]", 10)
    assert PASSWORD not in str(info.value) and "****" in str(info.value)
    assert info.value.stage == "query"
    assert conn.closed and conn.rollbacks >= 2


async def test_engine_refuses_unencrypted_when_tls_required(fake_pytds: dict[str, Any]) -> None:
    engine = SqlEngine()
    ctx = _ctx("disable")

    async def resolve(_: SourceContext) -> ResolvedTarget:
        return TARGET

    engine._resolve = resolve  # type: ignore[method-assign]
    with pytest.raises(ConnectorError) as info:
        await engine.run_query(ctx, "SELECT 1", 10)
    assert info.value.stage == "tls"
    assert "address" not in fake_pytds


def test_query_error_messages() -> None:
    driver = mssql.MsSqlDriver()
    lock = _db_error(tds_base.OperationalError, 1222, "Lock request time out period exceeded.")
    assert "locked" in driver.query_error_message(lock)
    bad = _db_error(tds_base.OperationalError, 207, "Invalid column name 'x'.")
    assert driver.query_error_message(bad) == "Database error: Invalid column name 'x'."
    assert "too long" in driver.query_error_message(TimeoutError())


# ------------------------------------------------------------------ execution


async def test_execute_readonly_caps_rows_and_always_rolls_back() -> None:
    conn = FakeConn()
    conn.results["FROM"] = ([("id", 3), ("total", 3)], [(i, i * 2) for i in range(50)])
    columns, rows = await mssql.MsSqlDriver().execute_readonly(conn, "SELECT TOP 6 ... FROM t", 5)
    assert columns == [("id", None), ("total", None)]
    assert len(rows) == 6 and rows[0] == [0, 0]
    assert conn.executed == [("SELECT TOP 6 ... FROM t", None)]  # sent as-is, no params
    assert conn.rollbacks == 1

    conn.fail_on = "FROM"
    with pytest.raises(RuntimeError):
        await mssql.MsSqlDriver().execute_readonly(conn, "SELECT a FROM t", 5)
    assert conn.rollbacks == 2


# ------------------------------------------------------------------ privileges


def test_read_only_login_is_clean() -> None:
    perms = ["CONNECT", "SELECT", "VIEW DATABASE STATE", "SHOWPLAN"]
    assert mssql.parse_mssql_privileges(perms, {name: False for name in mssql._ROLE_NAMES}) == []


def test_write_privileges_are_flagged() -> None:
    findings = mssql.parse_mssql_privileges(
        ["CONNECT", "SELECT", "INSERT", "delete", "ALTER ANY SCHEMA", "CREATE TABLE"],
        {"db_owner": True, "db_datawriter": True},
    )
    assert findings[0] == "member of db_owner"
    assert findings[1] == "member of db_datawriter"
    assert findings[2] == "ALTER ANY SCHEMA, CREATE TABLE, DELETE, INSERT on the database"


async def test_write_privileges_queries() -> None:
    conn = FakeConn()
    conn.results["fn_my_permissions"] = (None, [("CONNECT",), ("SELECT",), ("UPDATE",)])
    conn.results["IS_ROLEMEMBER"] = (None, [(0, 0, 1, 0)])
    findings = await mssql.MsSqlDriver().write_privileges(conn)
    assert findings == ["member of db_datawriter", "UPDATE on the database"]
    assert conn.rollbacks == 1


# ------------------------------------------------------------------ discovery


def _discovery_conn() -> FakeConn:
    conn = FakeConn()
    conn.results["INFORMATION_SCHEMA.TABLES"] = (
        None,
        [("dbo", "orders", "BASE TABLE", 1200), ("sales", "v_totals", "VIEW", None)],
    )
    conn.results["INFORMATION_SCHEMA.COLUMNS"] = (
        None,
        [
            ("dbo", "orders", "id", "int", None, "NO"),
            ("dbo", "orders", "note", "nvarchar", -1, "YES"),
            ("dbo", "orders", "code", "varchar", 12, "NO"),
            ("sales", "v_totals", "total", "decimal", None, "YES"),
        ],
    )
    return conn


async def test_discovery_mapping() -> None:
    conn = _discovery_conn()
    snap = await mssql.MsSqlDriver().discover(conn, _ctx(), limit=10)
    orders, view = snap.objects
    assert (orders.path, orders.kind, orders.namespace, orders.row_estimate) == (
        "dbo.orders",
        "table",
        "dbo",
        1200,
    )
    assert [(c.name, c.type, c.nullable) for c in orders.columns] == [
        ("id", "int", False),
        ("note", "nvarchar(max)", True),
        ("code", "varchar(12)", False),
    ]
    assert (view.path, view.kind, view.row_estimate) == ("sales.v_totals", "view", None)
    assert not snap.truncated
    assert "TOP (11)" in conn.executed[0][0]
    assert conn.executed[0][1] is None  # no schema filter
    assert conn.rollbacks == 1


async def test_discovery_respects_schemas_and_truncates() -> None:
    conn = _discovery_conn()
    snap = await mssql.MsSqlDriver().discover(conn, _ctx(schemas=["dbo", "sales"]), limit=1)
    assert snap.truncated and [o.path for o in snap.objects] == ["dbo.orders"]
    for sql, params in conn.executed:
        assert "TABLE_SCHEMA IN (%s, %s)" in sql
        assert params == ("dbo", "sales")


# ------------------------------------------------------------------ TLS adapter


def _self_signed(hostname: str) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


def _handshake(client_ctx: ssl.SSLContext, cert_host: str, tmp_path: Any) -> bytes:
    """Drive the adapter exactly like pytds.tls.establish_channel + EncryptedSocket do."""
    cert_pem, key_pem = _self_signed(cert_host)
    (tmp_path / "c.pem").write_bytes(cert_pem)
    (tmp_path / "k.pem").write_bytes(key_pem)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    if client_ctx.verify_mode == ssl.CERT_REQUIRED:
        client_ctx.load_verify_locations(cadata=cert_pem.decode())
    s_in, s_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    server = server_ctx.wrap_bio(s_in, s_out, server_side=True)

    shim = mssql._OpenSslShim.SSL
    client = shim.Connection(client_ctx)
    client.set_tlsext_host_name(b"db.example.com")
    client.set_connect_state()
    for _ in range(20):
        try:
            client.do_handshake()
            break
        except shim.WantReadError:
            with contextlib.suppress(shim.WantReadError):
                s_in.write(client.bio_read(mssql._BUFSIZE))  # "PRELOGIN" packet to server
            with contextlib.suppress(ssl.SSLWantReadError):
                server.do_handshake()
            client.bio_write(s_out.read())  # server's PRELOGIN response
    else:  # pragma: no cover
        raise AssertionError("handshake did not finish")
    server.do_handshake()
    client.sendall(b"hello tds")
    s_in.write(client.bio_read(mssql._BUFSIZE))
    return server.read(100)


def test_tls_adapter_verify_full_handshake(tmp_path: Any) -> None:
    context = mssql.tls_context("verify-full")
    assert context is not None
    assert _handshake(context, "db.example.com", tmp_path) == b"hello tds"


def test_tls_adapter_rejects_wrong_hostname(tmp_path: Any) -> None:
    context = mssql.tls_context("verify-full")
    assert context is not None
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(context, "evil.example.net", tmp_path)


def test_tls_adapter_require_skips_verification(tmp_path: Any) -> None:
    context = mssql.tls_context("require")
    assert context is not None
    assert _handshake(context, "evil.example.net", tmp_path) == b"hello tds"


def test_tls_adapter_installed_into_pytds() -> None:
    import pytds.tls

    assert pytds.tls.OPENSSL_AVAILABLE
    assert pytds.tls.OpenSSL is mssql._OpenSslShim  # type: ignore[attr-defined]
    with pytest.raises(ssl.SSLError):
        pytds.tls.create_context("/etc/some-ca.pem")
