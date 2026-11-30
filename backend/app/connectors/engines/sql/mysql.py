"""MySQL / MariaDB driver (aiomysql)."""

from __future__ import annotations

import re
import ssl
from typing import Any

import aiomysql
import pymysql

from app.connectors.engines.sql.drivers import SqlDriver, Stage
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.guards.network import ResolvedTarget
from app.connectors.sdk import ColumnInfo, ObjectInfo, SchemaSnapshot, SourceContext

_WRITE_PRIVS = (
    "ALL PRIVILEGES",
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "INDEX",
    "GRANT OPTION",
    "SUPER",
    "FILE",
)
_GRANT_RE = re.compile(r"^GRANT\s+(?P<privs>.+?)\s+ON\s+(?P<obj>\S+)\s+TO\s", re.IGNORECASE)


def parse_mysql_grants(lines: list[str]) -> list[str]:
    """Findings for grants that allow changing data, from SHOW GRANTS output."""
    findings: list[str] = []
    for line in lines:
        match = _GRANT_RE.match(line.strip())
        if not match:
            continue
        privs = [p.strip().upper() for p in match.group("privs").split(",")]
        # Column-level grants look like "UPDATE (col)": keep the verb.
        verbs = {p.split("(")[0].strip() for p in privs}
        risky = sorted(v for v in verbs if v in _WRITE_PRIVS)
        if risky:
            findings.append(f"{', '.join(risky)} on {match.group('obj')}")
    return findings


def _ssl_arg(sslmode: str) -> ssl.SSLContext | None:
    if sslmode == "disable":
        return None
    context = ssl.create_default_context()
    if sslmode == "require":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


class MySqlDriver(SqlDriver):
    name = "mysql"

    async def connect(self, ctx: SourceContext, target: ResolvedTarget) -> Any:
        cfg = ctx.config
        secret = ctx.secret
        assert isinstance(cfg, SqlConfig) and isinstance(secret, SqlSecret)  # noqa: S101
        host = target.host if cfg.sslmode == "verify-full" else target.pinned_ip
        timeout = ctx.settings.connector_timeout_seconds
        return await aiomysql.connect(
            host=host,
            port=target.port,
            user=cfg.username,
            password=secret.password.get_secret_value(),
            db=cfg.database,
            ssl=_ssl_arg(cfg.sslmode),
            connect_timeout=timeout,
            autocommit=True,
            init_command=(
                "SET SESSION TRANSACTION READ ONLY, "
                f"SESSION MAX_EXECUTION_TIME={int(ctx.settings.query_timeout_seconds * 1000)}"
            ),
            program_name="persyst",
        )

    async def close(self, conn: Any) -> None:
        conn.close()

    dialect = "mysql"

    def default_namespace(self, ctx: SourceContext) -> str:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        return cfg.database

    async def execute_readonly(
        self, conn: Any, sql: str, max_rows: int
    ) -> tuple[list[tuple[str, str | None]], list[list[Any]]]:
        async with conn.cursor() as cur:
            await cur.execute("START TRANSACTION READ ONLY")
            try:
                await cur.execute(sql)
                columns: list[tuple[str, str | None]] = [
                    (str(d[0]), None) for d in (cur.description or [])
                ]
                rows = await cur.fetchmany(max_rows + 1)
            finally:
                await cur.execute("ROLLBACK")
        return columns, [list(r) for r in rows]

    def query_error_message(self, exc: BaseException) -> str:
        if isinstance(exc, pymysql.err.MySQLError) and len(exc.args) >= 2:
            if exc.args[0] == 3024:
                return "The query took too long and was cancelled. Narrow it with filters."
            return f"Database error: {exc.args[1]}"[:500]
        if isinstance(exc, TimeoutError):
            return "The query took too long and was cancelled."
        return f"Query failed ({type(exc).__name__})."

    async def write_privileges(self, conn: Any) -> list[str]:
        async with conn.cursor() as cur:
            await cur.execute("SHOW GRANTS FOR CURRENT_USER()")
            lines = [row[0] for row in await cur.fetchall()]
        return parse_mysql_grants(lines)

    async def discover(self, conn: Any, ctx: SourceContext, limit: int) -> SchemaSnapshot:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT table_name AS name, table_type AS type, table_rows AS estimate "
                "FROM information_schema.tables WHERE table_schema = %s "
                "ORDER BY table_name LIMIT %s",
                (cfg.database, limit + 1),
            )
            tables = list(await cur.fetchall())
            truncated = len(tables) > limit
            tables = tables[:limit]
            await cur.execute(
                "SELECT table_name AS tbl, column_name AS name, column_type AS type, "
                "is_nullable = 'YES' AS nullable FROM information_schema.columns "
                "WHERE table_schema = %s ORDER BY table_name, ordinal_position",
                (cfg.database,),
            )
            columns: dict[str, list[ColumnInfo]] = {}
            for col in await cur.fetchall():
                columns.setdefault(col["tbl"], []).append(
                    ColumnInfo(name=col["name"], type=col["type"], nullable=bool(col["nullable"]))
                )
        objects = [
            ObjectInfo(
                path=f"{cfg.database}.{t['name']}",
                kind="view" if t["type"] == "VIEW" else "table",
                name=t["name"],
                namespace=cfg.database,
                columns=columns.get(t["name"], []),
                row_estimate=int(t["estimate"]) if t["estimate"] is not None else None,
            )
            for t in tables
        ]
        return SchemaSnapshot(objects=objects, truncated=truncated)

    def classify_error(self, exc: BaseException) -> tuple[Stage, str]:
        code = exc.args[0] if isinstance(exc, pymysql.err.MySQLError) and exc.args else None
        if code == 1045:
            return "auth", "Authentication failed. Check the username and password."
        if code == 1049:
            return "auth", "That database doesn't exist on the server."
        if code in (1044, 1227):
            return "auth", "This user isn't allowed to access that database."
        if code == 2026 or isinstance(exc, ssl.SSLError):
            return "tls", "The TLS handshake failed. Check the SSL mode and server certificate."
        if code in (2003, 2013) or isinstance(exc, (TimeoutError, OSError)):
            return (
                "network",
                "Couldn't connect. Check host and port, and that our IP is allowlisted.",
            )
        return "network", f"Connection failed ({type(exc).__name__})."
