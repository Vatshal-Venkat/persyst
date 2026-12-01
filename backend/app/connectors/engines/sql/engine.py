"""SQL engine: staged connection test, schema discovery and read-only query execution.

Queries reaching run_query must already have passed guards.sql_validator; execution adds a
READ ONLY transaction, a statement timeout and a row cap underneath that.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, ClassVar

from app.connectors.engines.sql.drivers import MAX_OBJECTS, SqlDriver
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.engines.sql.mssql import MsSqlDriver
from app.connectors.engines.sql.mysql import MySqlDriver
from app.connectors.engines.sql.postgres import PostgresDriver
from app.connectors.guards.network import (
    BlockedTarget,
    ResolvedTarget,
    UnresolvableTarget,
    denied_networks,
    resolve_target,
)
from app.connectors.results import QueryResult, ResultColumn, to_jsonable
from app.connectors.sdk import (
    ConnectorError,
    SchemaSnapshot,
    SourceContext,
    SqlQueryEngine,
    StageRecorder,
    TestReport,
)

DRIVERS: dict[str, SqlDriver] = {
    "postgres": PostgresDriver(),
    "mysql": MySqlDriver(),
    "mssql": MsSqlDriver(),
}

STAGES = [
    ("network", "Host reachable"),
    ("tls", "Encrypted connection"),
    ("auth", "Signed in"),
    ("privileges", "Read-only access"),
    ("metadata", "Tables visible"),
]
_ORDER = [key for key, _ in STAGES]
UNENCRYPTED = "This connection is not encrypted (allowed in development only)."


class SqlEngine(SqlQueryEngine):
    key = "sql"
    config_model = SqlConfig
    secret_model = SqlSecret
    profiles: ClassVar[frozenset[str]] = frozenset(DRIVERS)

    def _driver(self, ctx: SourceContext) -> SqlDriver:
        driver = DRIVERS.get(ctx.profile or "")
        if driver is None:
            raise ConnectorError(f"Unsupported SQL dialect: {ctx.profile}")
        return driver

    async def _resolve(self, ctx: SourceContext) -> ResolvedTarget:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        return await resolve_target(
            cfg.host,
            cfg.port,
            allow_private=ctx.settings.connector_allow_private_hosts,
            extra_denied=denied_networks(ctx.settings.connector_denied_cidrs),
            dns_timeout=ctx.settings.connector_timeout_seconds,
        )

    async def _connect(self, ctx: SourceContext) -> tuple[Any, ResolvedTarget]:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        driver = self._driver(ctx)
        try:
            target = await self._resolve(ctx)
        except BlockedTarget as exc:
            msg = f"Blocked: {exc}. Persyst only connects to public addresses."
            raise ConnectorError(msg, stage="network") from None
        except UnresolvableTarget:
            raise ConnectorError(
                f"Couldn't find a server called {cfg.host}.", stage="network"
            ) from None

        if cfg.sslmode == "disable" and ctx.settings.connector_require_tls:
            raise ConnectorError(
                "Unencrypted connections aren't allowed. Use SSL mode 'require' or 'verify-full'.",
                stage="tls",
            )
        try:
            conn = await asyncio.wait_for(
                driver.connect(ctx, target), timeout=ctx.settings.connector_timeout_seconds + 2
            )
        except Exception as exc:
            stage, message = driver.classify_error(exc)
            raise ConnectorError(ctx.scrub(message), stage=stage) from None
        return conn, target

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        cfg = ctx.config
        assert isinstance(cfg, SqlConfig)  # noqa: S101
        driver = self._driver(ctx)
        rec = StageRecorder(STAGES)
        try:
            conn, target = await self._connect(ctx)
        except ConnectorError as exc:
            failed = exc.stage or "network"
            for key in _ORDER[: _ORDER.index(failed)]:
                if key == "tls" and cfg.sslmode == "disable":
                    rec.warn("tls", UNENCRYPTED)
                else:
                    rec.passed(key)
            rec.fail(failed, str(exc))
            return rec.report()

        rec.passed("network", f"{target.host}:{target.port}")
        if cfg.sslmode == "disable":
            rec.warn("tls", UNENCRYPTED)
        else:
            rec.passed("tls", "Certificate verified" if cfg.sslmode == "verify-full" else None)
        rec.passed("auth", f"as {cfg.username}")

        current = "privileges"
        try:
            findings = await driver.write_privileges(conn)
            if findings:
                rec.warn(
                    "privileges",
                    "This user can change data ("
                    + "; ".join(findings[:3])
                    + "). Persyst only reads, but a read-only user is strongly recommended.",
                )
            else:
                rec.passed("privileges", "Read-only")

            current = "metadata"
            snapshot = await driver.discover(conn, ctx, limit=MAX_OBJECTS)
            count = len(snapshot.objects)
            if count:
                rec.passed(
                    "metadata", f"{count}{'+' if snapshot.truncated else ''} tables and views"
                )
            else:
                rec.warn("metadata", "No tables are visible to this user.")
        except Exception as exc:
            rec.fail(current, ctx.scrub(f"Couldn't read metadata ({type(exc).__name__})."))
        finally:
            await driver.close(conn)
        return rec.report()

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        driver = self._driver(ctx)
        conn, _ = await self._connect(ctx)
        try:
            return await driver.discover(conn, ctx, limit=MAX_OBJECTS)
        except Exception as exc:
            raise ConnectorError(
                ctx.scrub(f"Schema discovery failed ({type(exc).__name__}).")
            ) from None
        finally:
            await driver.close(conn)

    # ------------------------------------------------------------ querying

    def dialect(self, ctx: SourceContext) -> str:
        return self._driver(ctx).dialect

    def default_namespace(self, ctx: SourceContext) -> str:
        return self._driver(ctx).default_namespace(ctx)

    async def run_query(self, ctx: SourceContext, sql: str, max_rows: int) -> QueryResult:
        """Execute an already-validated SELECT. Raises ConnectorError with a safe message."""
        driver = self._driver(ctx)
        conn, _ = await self._connect(ctx)
        started = time.perf_counter()
        try:
            columns, rows = await asyncio.wait_for(
                driver.execute_readonly(conn, sql, max_rows),
                timeout=ctx.settings.query_timeout_seconds + 5,
            )
        except Exception as exc:
            raise ConnectorError(
                ctx.scrub(driver.query_error_message(exc)), stage="query"
            ) from None
        finally:
            with contextlib.suppress(Exception):  # closing a possibly broken connection
                await driver.close(conn)
        return QueryResult(
            columns=[ResultColumn(name=name, type=type_) for name, type_ in columns],
            rows=[[to_jsonable(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
