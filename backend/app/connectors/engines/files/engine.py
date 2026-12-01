"""Files engine: uploaded CSV/Excel files, queried with SQL through DuckDB.

Each query runs in a fresh in-memory DuckDB connection that sees only this source's tables
(as views over its Parquet files). File and network access is then switched off and the
configuration locked, beneath the SQL validator that already ran in chat.
"""

# ruff: noqa: S608  (DuckDB SQL built only from our own paths/names, quoted via duck.py)

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any

import duckdb

from app.connectors.engines.files.duck import locked_connection, posix, sql_string
from app.connectors.engines.files.store import FileStore, store_for
from app.connectors.results import QueryResult, ResultColumn, to_jsonable
from app.connectors.sdk import (
    ColumnInfo,
    ConnectorError,
    EngineConfig,
    EngineSecret,
    ObjectInfo,
    SchemaSnapshot,
    SourceContext,
    SqlQueryEngine,
    StageRecorder,
    TestReport,
)

NAMESPACE = "main"
STAGES = [("files", "Files uploaded"), ("readable", "Files readable")]


class FilesConfig(EngineConfig):
    """Nothing to configure: data arrives through uploads."""


class FilesSecret(EngineSecret):
    """No credentials."""


def _describe(path: Path) -> tuple[list[ColumnInfo], int]:
    conn = locked_connection(read_files=[path])
    try:
        rel = f"read_parquet({sql_string(posix(path))})"
        cols = conn.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
        row = conn.execute(f"SELECT count(*) FROM {rel}").fetchone()
    finally:
        conn.close()
    columns = [ColumnInfo(name=str(c[0]), type=str(c[1]), nullable=True) for c in cols]
    return columns, int(row[0]) if row else 0


def _clean_error(exc: Exception, store: FileStore, tables: dict[str, Path]) -> str:
    """DuckDB's message, minus any storage paths, for the model to correct its SQL."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    for path in tables.values():
        for variant in {str(path), posix(path), str(path.parent), posix(path.parent)}:
            text = text.replace(variant, "<file>")
    root = getattr(store, "root", None)
    if root is not None:
        text = text.replace(str(root), "<storage>").replace(Path(root).as_posix(), "<storage>")
    return text[:500]


def _visible_tables(
    ctx: SourceContext, tables: dict[str, Path]
) -> dict[str, tuple[Path, list[str]]]:
    """Exposed tables with only their visible columns, from ctx.extras["exposed_columns"]
    ({"main.sales": ["id", "amount"]}). Missing or malformed -> nothing (fail closed)."""
    exposed = ctx.extras.get("exposed_columns")
    if not isinstance(exposed, dict):
        raise ConnectorError("No tables are exposed for this source.", stage="query")
    out: dict[str, tuple[Path, list[str]]] = {}
    for path, columns in exposed.items():
        namespace, _, name = str(path).lower().partition(".")
        if namespace != NAMESPACE or name not in tables or not isinstance(columns, list):
            continue
        cols = [str(c) for c in columns if isinstance(c, str)]
        if cols:
            out[name] = (tables[name], cols)
    if not out:
        raise ConnectorError("No tables are exposed for this source.", stage="query")
    return out


class FilesEngine(SqlQueryEngine):
    key = "files"
    config_model = FilesConfig
    secret_model = FilesSecret

    def _tables(self, ctx: SourceContext) -> tuple[FileStore, dict[str, Path]]:
        store = store_for(ctx.settings)
        return store, store.tables(ctx.tenant_id, ctx.source_id)

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        rec = StageRecorder(STAGES)
        _, tables = self._tables(ctx)
        if not tables:
            rec.warn("files", "No files uploaded yet. Upload a CSV or Excel file.")
            return rec.report()
        rec.passed("files", f"{len(tables)} table{'s' if len(tables) != 1 else ''}")
        broken = []
        for name, path in tables.items():
            try:
                await asyncio.to_thread(_describe, path)
            except Exception:
                broken.append(name)
        if broken:
            rec.fail("readable", f"Couldn't read: {', '.join(broken[:5])}. Upload them again.")
        else:
            rec.passed("readable")
        return rec.report()

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        store, tables = self._tables(ctx)
        objects = []
        for name in tables:
            key = store.key(ctx.tenant_id, ctx.source_id, name)
            try:
                columns, rows = await asyncio.to_thread(_describe, tables[name])
            except Exception:
                raise ConnectorError(f"Couldn't read the uploaded table '{name}'.") from None
            meta = store.meta(key)
            origin = str(meta.get("filename") or "")[:255]
            if meta.get("sheet"):
                origin += f", sheet {str(meta['sheet'])[:100]}"
            objects.append(
                ObjectInfo(
                    path=f"{NAMESPACE}.{name}",
                    kind="table",
                    name=name,
                    namespace=NAMESPACE,
                    columns=columns,
                    row_estimate=rows,
                    description=f"Uploaded from {origin}" if origin else None,
                )
            )
        return SchemaSnapshot(objects=objects)

    # ------------------------------------------------------------ querying

    def dialect(self, ctx: SourceContext) -> str:
        return "duckdb"

    def default_namespace(self, ctx: SourceContext) -> str:
        return NAMESPACE

    async def run_query(self, ctx: SourceContext, sql: str, max_rows: int) -> QueryResult:
        """Execute an already-validated SELECT. Raises ConnectorError with a safe message."""
        store, tables = self._tables(ctx)
        visible = _visible_tables(ctx, tables)
        started = time.perf_counter()
        holder: list[duckdb.DuckDBPyConnection] = []

        def work() -> tuple[list[tuple[str, str]], list[tuple[Any, ...]]]:
            conn = locked_connection(tables=visible)
            holder.append(conn)
            try:
                cur = conn.execute(sql)
                columns = [(str(d[0]), str(d[1])) for d in (cur.description or [])]
                return columns, cur.fetchmany(max_rows + 1)
            finally:
                conn.close()

        task = asyncio.ensure_future(asyncio.to_thread(work))
        try:
            columns, rows = await asyncio.wait_for(
                asyncio.shield(task), timeout=ctx.settings.query_timeout_seconds
            )
        except TimeoutError:
            for conn in holder:
                with contextlib.suppress(Exception):  # may already be closed
                    conn.interrupt()
            await asyncio.gather(task, return_exceptions=True)
            raise ConnectorError(
                f"The query took longer than {ctx.settings.query_timeout_seconds:g}s and was "
                "stopped.",
                stage="query",
            ) from None
        except duckdb.Error as exc:
            raise ConnectorError(
                f"The query failed: {_clean_error(exc, store, tables)}", stage="query"
            ) from None
        except Exception as exc:
            raise ConnectorError(
                f"The query failed ({type(exc).__name__}).", stage="query"
            ) from None
        return QueryResult(
            columns=[ResultColumn(name=name, type=type_) for name, type_ in columns],
            rows=[[to_jsonable(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
