"""PostgreSQL driver (asyncpg). Also used by Postgres-compatible presets (Supabase, Neon...)."""

from __future__ import annotations

import ssl
from typing import Any

import asyncpg

from app.connectors.engines.sql.drivers import SqlDriver, Stage
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.guards.network import ResolvedTarget
from app.connectors.sdk import ColumnInfo, ObjectInfo, SchemaSnapshot, SourceContext

_OBJECTS_SQL = """
SELECT c.oid, n.nspname AS schema, c.relname AS name, c.relkind::text AS kind,
       c.reltuples::bigint AS estimate
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%'
  AND NOT c.relispartition
  AND has_table_privilege(c.oid, 'SELECT')
  AND (cardinality($1::text[]) = 0 OR n.nspname = ANY($1::text[]))
ORDER BY n.nspname, c.relname
LIMIT $2
"""

_COLUMNS_SQL = """
SELECT a.attrelid AS oid, a.attname AS name,
       format_type(a.atttypid, a.atttypmod) AS type, NOT a.attnotnull AS nullable
FROM pg_attribute a
WHERE a.attrelid = ANY($1::oid[]) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum
"""

_WRITE_GRANTS_SQL = """
SELECT n.nspname || '.' || c.relname AS object,
       array_remove(ARRAY[
         CASE WHEN has_table_privilege(c.oid, 'INSERT') THEN 'INSERT' END,
         CASE WHEN has_table_privilege(c.oid, 'UPDATE') THEN 'UPDATE' END,
         CASE WHEN has_table_privilege(c.oid, 'DELETE') THEN 'DELETE' END,
         CASE WHEN has_table_privilege(c.oid, 'TRUNCATE') THEN 'TRUNCATE' END
       ], NULL) AS privs
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%'
  AND (has_table_privilege(c.oid, 'INSERT') OR has_table_privilege(c.oid, 'UPDATE')
       OR has_table_privilege(c.oid, 'DELETE') OR has_table_privilege(c.oid, 'TRUNCATE'))
ORDER BY 1
LIMIT 5
"""


def _ssl_arg(sslmode: str) -> ssl.SSLContext | bool:
    if sslmode == "disable":
        return False
    context = ssl.create_default_context()
    if sslmode == "require":  # encrypt, but don't verify the certificate (libpq semantics)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


class PostgresDriver(SqlDriver):
    name = "postgres"

    async def connect(self, ctx: SourceContext, target: ResolvedTarget) -> Any:
        cfg = ctx.config
        secret = ctx.secret
        assert isinstance(cfg, SqlConfig) and isinstance(secret, SqlSecret)  # noqa: S101
        # Connect to the pinned (already vetted) IP. verify-full needs the hostname for
        # certificate checks, so it reconnects by name; that path re-resolves DNS.
        host = target.host if cfg.sslmode == "verify-full" else target.pinned_ip
        timeout = ctx.settings.connector_timeout_seconds
        return await asyncpg.connect(
            host=host,
            port=target.port,
            user=cfg.username,
            password=secret.password.get_secret_value(),
            database=cfg.database,
            ssl=_ssl_arg(cfg.sslmode),
            timeout=timeout,
            command_timeout=ctx.settings.query_timeout_seconds + 5,
            server_settings={
                "application_name": "persyst",
                "default_transaction_read_only": "on",
                "statement_timeout": str(int(ctx.settings.query_timeout_seconds * 1000)),
            },
        )

    async def close(self, conn: Any) -> None:
        await conn.close(timeout=5)

    dialect = "postgres"

    def default_namespace(self, ctx: SourceContext) -> str:
        return "public"

    async def execute_readonly(
        self, conn: Any, sql: str, max_rows: int
    ) -> tuple[list[tuple[str, str | None]], list[list[Any]]]:
        async with conn.transaction(readonly=True, isolation="repeatable_read"):
            stmt = await conn.prepare(sql)
            columns = [(attr.name, attr.type.name) for attr in stmt.get_attributes()]
            records = await stmt.fetch()
        return columns, [list(r.values()) for r in records[: max_rows + 1]]

    def query_error_message(self, exc: BaseException) -> str:
        if isinstance(exc, asyncpg.QueryCanceledError):
            return (
                "The query took too long and was cancelled. Narrow it with filters or aggregates."
            )
        if isinstance(exc, asyncpg.PostgresError):
            message = exc.args[0] if exc.args else type(exc).__name__
            return f"Database error: {message}"[:500]
        if isinstance(exc, TimeoutError):
            return "The query took too long and was cancelled."
        return f"Query failed ({type(exc).__name__})."

    async def write_privileges(self, conn: Any) -> list[str]:
        role = await conn.fetchrow(
            "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user"
        )
        findings: list[str] = []
        if role and role["rolsuper"]:
            findings.append("the user is a superuser")
        elif role and (role["rolcreaterole"] or role["rolcreatedb"]):
            findings.append("the user can create roles or databases")
        for row in await conn.fetch(_WRITE_GRANTS_SQL):
            findings.append(f"{', '.join(row['privs'])} on {row['object']}")
        return findings

    async def discover(self, conn: Any, ctx: SourceContext, limit: int) -> SchemaSnapshot:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        rows = await conn.fetch(_OBJECTS_SQL, cfg.schemas, limit + 1)
        truncated = len(rows) > limit
        rows = rows[:limit]
        columns: dict[int, list[ColumnInfo]] = {}
        if rows:
            for col in await conn.fetch(_COLUMNS_SQL, [r["oid"] for r in rows]):
                columns.setdefault(col["oid"], []).append(
                    ColumnInfo(name=col["name"], type=col["type"], nullable=col["nullable"])
                )
        objects = [
            ObjectInfo(
                path=f"{r['schema']}.{r['name']}",
                kind="view" if r["kind"] in ("v", "m") else "table",
                name=r["name"],
                namespace=r["schema"],
                columns=columns.get(r["oid"], []),
                row_estimate=r["estimate"]
                if r["estimate"] is not None and r["estimate"] >= 0
                else None,
            )
            for r in rows
        ]
        return SchemaSnapshot(objects=objects, truncated=truncated)

    def classify_error(self, exc: BaseException) -> tuple[Stage, str]:
        if isinstance(exc, asyncpg.InvalidPasswordError):
            return "auth", "Authentication failed. Check the username and password."
        if isinstance(exc, asyncpg.InvalidAuthorizationSpecificationError):
            return (
                "auth",
                "The server rejected this user (does the user exist and may it connect?).",
            )
        if isinstance(exc, asyncpg.InvalidCatalogNameError):
            return "auth", "That database doesn't exist on the server."
        if isinstance(exc, ssl.SSLError) or "SSL" in str(exc):
            return "tls", "The TLS handshake failed. Check the SSL mode and server certificate."
        if isinstance(exc, TimeoutError):
            return (
                "network",
                "Timed out connecting. Is the server reachable and our IP allowlisted?",
            )
        if isinstance(exc, OSError):
            return (
                "network",
                "Couldn't connect. Check host and port, and that our IP is allowlisted.",
            )
        if isinstance(exc, asyncpg.PostgresError):
            return "auth", f"The server refused the connection ({type(exc).__name__})."
        return "network", f"Connection failed ({type(exc).__name__})."
