"""Microsoft SQL Server / Azure SQL driver (python-tds, pure Python, no ODBC).

pytds is synchronous, so every call runs in a worker thread with socket-level timeouts.

Network/TLS:
- We open the TCP socket ourselves to the SSRF-vetted, pinned IP and hand it to pytds, while
  `dsn` stays the real hostname. The hostname is what TLS verifies (SNI + certificate check)
  and what goes into the TDS login packet, so no DNS lookup happens after the SSRF check.
- pytds implements TLS with pyOpenSSL, which isn't installed here. We plug in a small adapter
  (`_StdlibTls`) that gives pytds the few pyOpenSSL calls it uses, backed by the stdlib `ssl`
  module (MemoryBIO). Certificate + hostname verification therefore use Python's standard
  checks (`verify-full`), or encryption without verification (`require`, libpq semantics).
- Residual risk: if the server answers the login with a routing redirect (Azure SQL
  "Redirect" connection policy, or read-only routing), pytds itself opens a new socket to the
  redirect target without our SSRF check. We never request read-only intent (which is what
  triggers AG read-only routing); Azure's Redirect policy only applies to clients inside Azure.

Read-only: SQL Server has no READ ONLY transaction. Every query runs inside an explicit
transaction (autocommit off) that is always rolled back, under READ COMMITTED with a lock
timeout and a socket-level query timeout; the validator (single SELECT, no hints/INTO/EXEC,
denied functions) is the primary guard, and a read-only login is strongly recommended.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import socket
import ssl
from typing import Any

import pytds  # type: ignore[import-untyped]
import pytds.tls  # type: ignore[import-untyped]
from pytds import tds_base

from app.connectors.engines.sql.drivers import SqlDriver, Stage
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.guards.network import ResolvedTarget
from app.connectors.sdk import ColumnInfo, ObjectInfo, SchemaSnapshot, SourceContext

# ------------------------------------------------------------------ TLS adapter for pytds

_BUFSIZE = 65536
# The stdlib SSLContext for the connection being opened in this thread (set per call, so
# sources with different SSL modes never share state).
_TLS_CONTEXT: contextvars.ContextVar[ssl.SSLContext | None] = contextvars.ContextVar(
    "persyst_mssql_tls", default=None
)
_TLS_MARKER = "persyst-stdlib-tls"  # passed as pytds' `cafile` just to switch TLS on


class _WantReadError(Exception):
    pass


class _StdlibTlsConnection:
    """The subset of OpenSSL.SSL.Connection that pytds.tls uses, on ssl.SSLObject."""

    def __init__(self, context: ssl.SSLContext) -> None:
        self._context = context
        self._incoming = ssl.MemoryBIO()
        self._outgoing = ssl.MemoryBIO()
        self._hostname: str | None = None
        self._obj: ssl.SSLObject | None = None

    def set_tlsext_host_name(self, name: bytes) -> None:
        self._hostname = name.decode("ascii")

    def set_connect_state(self) -> None:
        self._obj = self._context.wrap_bio(
            self._incoming, self._outgoing, server_side=False, server_hostname=self._hostname
        )

    def _ssl(self) -> ssl.SSLObject:
        if self._obj is None:
            raise ssl.SSLError("TLS connection not started")
        return self._obj

    def do_handshake(self) -> None:
        try:
            self._ssl().do_handshake()
        except ssl.SSLWantReadError:
            raise _WantReadError from None

    def bio_read(self, size: int) -> bytes:
        data = self._outgoing.read(size)
        if not data:
            raise _WantReadError
        return data

    def bio_write(self, data: bytes) -> int:
        return self._incoming.write(data)

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = self._ssl().write(view)
            view = view[written:]

    def recv(self, size: int) -> bytes:
        try:
            return self._ssl().read(size)
        except ssl.SSLWantReadError:
            raise _WantReadError from None

    def shutdown(self) -> None:
        with contextlib.suppress(ssl.SSLError, ValueError, OSError):
            self._ssl().unwrap()

    def get_peer_certificate(self) -> Any:  # pragma: no cover - validate_host is off
        raise NotImplementedError


class _SslNamespace:
    Connection = _StdlibTlsConnection
    WantReadError = _WantReadError


class _OpenSslShim:
    SSL = _SslNamespace


def _create_context(cafile: str) -> ssl.SSLContext:
    context = _TLS_CONTEXT.get()
    if cafile != _TLS_MARKER or context is None:
        raise ssl.SSLError("TLS context not configured")
    return context


def _install_tls_adapter() -> None:
    pytds.tls.OpenSSL = _OpenSslShim
    pytds.tls.OPENSSL_AVAILABLE = True
    pytds.tls.create_context = _create_context


_install_tls_adapter()


def tls_context(sslmode: str) -> ssl.SSLContext | None:
    if sslmode == "disable":
        return None
    context = ssl.create_default_context()
    # TDS 7.x tunnels the handshake through PRELOGIN packets and pytds only flushes handshake
    # bytes while do_handshake() is pending; TLS 1.3 finishes with a client flight after
    # do_handshake() returns, so pin 1.2 (as pytds does with pyOpenSSL's TLSv1_2_METHOD).
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    if sslmode == "require":  # encrypt, but don't verify the certificate (libpq semantics)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


# ------------------------------------------------------------------ SQL

_TABLES_SQL = """
SELECT TOP ({limit}) t.TABLE_SCHEMA, t.TABLE_NAME, t.TABLE_TYPE,
  (SELECT SUM(p.rows) FROM sys.partitions p
    WHERE p.object_id = OBJECT_ID(QUOTENAME(t.TABLE_SCHEMA) + '.' + QUOTENAME(t.TABLE_NAME))
      AND p.index_id IN (0, 1)) AS estimate
FROM INFORMATION_SCHEMA.TABLES t
WHERE t.TABLE_SCHEMA NOT IN ('sys', 'INFORMATION_SCHEMA'){schema_filter}
ORDER BY t.TABLE_SCHEMA, t.TABLE_NAME
"""

_COLUMNS_SQL = """
SELECT c.TABLE_SCHEMA, c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE,
       c.CHARACTER_MAXIMUM_LENGTH, c.IS_NULLABLE
FROM INFORMATION_SCHEMA.COLUMNS c
WHERE c.TABLE_SCHEMA NOT IN ('sys', 'INFORMATION_SCHEMA'){schema_filter}
ORDER BY c.TABLE_SCHEMA, c.TABLE_NAME, c.ORDINAL_POSITION
"""

_PERMISSIONS_SQL = "SELECT permission_name FROM fn_my_permissions(NULL, 'DATABASE')"
_ROLES_SQL = (
    "SELECT IS_SRVROLEMEMBER('sysadmin'), IS_ROLEMEMBER('db_owner'), "
    "IS_ROLEMEMBER('db_datawriter'), IS_ROLEMEMBER('db_ddladmin')"
)
_ROLE_NAMES = ("sysadmin", "db_owner", "db_datawriter", "db_ddladmin")
_WRITE_PERMISSIONS = frozenset({"INSERT", "UPDATE", "DELETE", "CONTROL", "TAKE OWNERSHIP"})


def parse_mssql_privileges(permissions: list[str], roles: dict[str, bool]) -> list[str]:
    """Findings that show the login can change data, from fn_my_permissions + role checks."""
    findings = [f"member of {name}" for name in _ROLE_NAMES if roles.get(name)]
    risky = sorted(
        {
            p.upper()
            for p in permissions
            if p.upper() in _WRITE_PERMISSIONS or p.upper().startswith(("ALTER", "CREATE"))
        }
    )
    if risky:
        shown = ", ".join(risky[:6]) + (" ..." if len(risky) > 6 else "")
        findings.append(f"{shown} on the database")
    return findings


def _type_name(data_type: str, length: int | None) -> str:
    if length is None:
        return data_type
    return f"{data_type}({'max' if length == -1 else length})"


def _schema_filter(schemas: list[str]) -> tuple[str, tuple[str, ...]]:
    if not schemas:
        return "", ()
    placeholders = ", ".join(["%s"] * len(schemas))
    return f" AND TABLE_SCHEMA IN ({placeholders})", tuple(schemas)


class _NamedInstanceError(ValueError):
    pass


# Error numbers: https://learn.microsoft.com/sql/relational-databases/errors-events/
_AUTH_ERRORS = {18456: "Authentication failed. Check the username and password."}
_LOCKED_ERRORS = {18486, 18487, 18488}
_DB_ERRORS = {4060, 916}


class MsSqlDriver(SqlDriver):
    name = "mssql"
    dialect = "tsql"

    async def connect(self, ctx: SourceContext, target: ResolvedTarget) -> Any:
        cfg = ctx.config
        secret = ctx.secret
        assert isinstance(cfg, SqlConfig) and isinstance(secret, SqlSecret)  # noqa: S101
        if "\\" in cfg.host:
            raise _NamedInstanceError
        context = tls_context(cfg.sslmode)
        timeout = float(ctx.settings.connector_timeout_seconds)
        query_timeout = float(ctx.settings.query_timeout_seconds)
        password = secret.password.get_secret_value()

        def _open() -> Any:
            _TLS_CONTEXT.set(context)
            sock = socket.create_connection((target.pinned_ip, target.port), timeout)
            try:
                conn = pytds.connect(
                    dsn=target.host,
                    port=target.port,
                    database=cfg.database,
                    user=cfg.username,
                    password=password,
                    sock=sock,
                    login_timeout=timeout,
                    timeout=query_timeout,
                    appname="persyst",
                    autocommit=False,
                    cafile=_TLS_MARKER if context is not None else None,
                    validate_host=False,  # the stdlib context checks the hostname (verify-full)
                    disable_connect_retry=True,  # a retry would reuse the closed socket
                    bytes_to_unicode=True,
                )
            except BaseException:
                sock.close()
                raise
            try:
                with conn.cursor() as cur:
                    cur.execute(_session_setup(query_timeout))
                conn.rollback()
            except BaseException:
                conn.close()
                raise
            return conn

        return await asyncio.to_thread(_open)

    async def close(self, conn: Any) -> None:
        await asyncio.to_thread(conn.close)

    def default_namespace(self, ctx: SourceContext) -> str:
        return "dbo"

    async def execute_readonly(
        self, conn: Any, sql: str, max_rows: int
    ) -> tuple[list[tuple[str, str | None]], list[list[Any]]]:
        def _run() -> tuple[list[tuple[str, str | None]], list[list[Any]]]:
            try:
                with conn.cursor() as cur:
                    cur.execute(sql)  # no params: pytds sends it as-is (no % formatting)
                    columns: list[tuple[str, str | None]] = [
                        (str(d[0]), None) for d in (cur.description or [])
                    ]
                    rows = cur.fetchmany(max_rows + 1)
            finally:
                conn.rollback()
            return columns, [list(r) for r in rows]

        return await asyncio.to_thread(_run)

    def query_error_message(self, exc: BaseException) -> str:
        if isinstance(exc, tds_base.DatabaseError):
            if exc.msg_no == 1222:
                return "The data is locked by another transaction; try again shortly."
            return f"Database error: {exc.text}"[:500]
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return "The query took too long and was cancelled. Narrow it with filters."
        return f"Query failed ({type(exc).__name__})."

    async def write_privileges(self, conn: Any) -> list[str]:
        def _check() -> list[str]:
            try:
                with conn.cursor() as cur:
                    cur.execute(_PERMISSIONS_SQL)
                    permissions = [str(r[0]) for r in cur.fetchall()]
                    cur.execute(_ROLES_SQL)
                    row = cur.fetchone() or ()
            finally:
                conn.rollback()
            roles = {name: bool(v) for name, v in zip(_ROLE_NAMES, row, strict=False)}
            return parse_mssql_privileges(permissions, roles)

        return await asyncio.to_thread(_check)

    async def discover(self, conn: Any, ctx: SourceContext, limit: int) -> SchemaSnapshot:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        schema_filter, params = _schema_filter(cfg.schemas)

        def _fetch() -> tuple[list[Any], list[Any]]:
            try:
                with conn.cursor() as cur:
                    sql = _TABLES_SQL.format(limit=limit + 1, schema_filter=schema_filter)
                    cur.execute(sql, params or None)
                    tables = list(cur.fetchall())
                    sql = _COLUMNS_SQL.format(schema_filter=schema_filter)
                    cur.execute(sql, params or None)
                    columns = list(cur.fetchall())
            finally:
                conn.rollback()
            return tables, columns

        tables, column_rows = await asyncio.to_thread(_fetch)
        return build_snapshot(tables, column_rows, limit)

    def classify_error(self, exc: BaseException) -> tuple[Stage, str]:
        if isinstance(exc, _NamedInstanceError):
            return "network", "Named instances (host\\instance) aren't supported; use the port."
        if isinstance(exc, ssl.SSLError):
            return "tls", "The TLS handshake failed. Check the SSL mode and server certificate."
        if isinstance(exc, tds_base.DatabaseError):
            if exc.msg_no in _AUTH_ERRORS:
                return "auth", _AUTH_ERRORS[exc.msg_no]
            if exc.msg_no in _LOCKED_ERRORS:
                return "auth", "The login is locked or its password has expired."
            if exc.msg_no in _DB_ERRORS:
                return "auth", "That database doesn't exist or this user can't open it."
            if isinstance(exc, tds_base.LoginError):
                return "auth", "Authentication failed. Check the username and password."
        if isinstance(exc, tds_base.Error) and "encrypt" in str(exc).lower():
            return "tls", "The server and Persyst couldn't agree on encryption. Check the SSL mode."
        if isinstance(exc, (TimeoutError, OSError, tds_base.ClosedConnectionError)):
            return (
                "network",
                "Couldn't connect. Check host and port, and that our IP is allowlisted.",
            )
        return "network", f"Connection failed ({type(exc).__name__})."


def _session_setup(query_timeout: float) -> str:
    lock_ms = max(1000, int(query_timeout * 1000))
    return (
        "SET NOCOUNT ON; SET TRANSACTION ISOLATION LEVEL READ COMMITTED; "
        f"SET LOCK_TIMEOUT {lock_ms}; SET DEADLOCK_PRIORITY LOW; SET IMPLICIT_TRANSACTIONS OFF"
    )


def build_snapshot(tables: list[Any], column_rows: list[Any], limit: int) -> SchemaSnapshot:
    columns: dict[tuple[str, str], list[ColumnInfo]] = {}
    for schema, table, name, data_type, length, nullable in column_rows:
        columns.setdefault((schema, table), []).append(
            ColumnInfo(
                name=name,
                type=_type_name(str(data_type), length),
                nullable=str(nullable).upper() == "YES",
            )
        )
    truncated = len(tables) > limit
    objects = [
        ObjectInfo(
            path=f"{schema}.{name}",
            kind="view" if str(kind).upper() == "VIEW" else "table",
            name=name,
            namespace=schema,
            columns=columns.get((schema, name), []),
            row_estimate=int(estimate) if estimate is not None else None,
        )
        for schema, name, kind, estimate in tables[:limit]
    ]
    return SchemaSnapshot(objects=objects, truncated=truncated)
