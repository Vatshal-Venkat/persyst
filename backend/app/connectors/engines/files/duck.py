"""Locked-down, in-process DuckDB connections.

Every connection is fresh and in-memory. It can read exactly the files we list (and write only
into the directories we list), then file/network access is disabled and the configuration is
locked, so a query can't re-enable it, ATTACH databases, read other paths or load extensions.
"""

# ruff: noqa: S608  (DuckDB SQL built only from our own paths/names, quoted via duck.py)

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import duckdb

BASE_CONFIG: dict[str, str | bool | int] = {
    "autoload_known_extensions": False,
    "autoinstall_known_extensions": False,
    "allow_community_extensions": False,
    "threads": 2,
    "memory_limit": "512MB",
}


def sql_string(value: str) -> str:
    """A single-quoted SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def sql_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def posix(path: Path) -> str:
    return path.resolve().as_posix()


def locked_connection(
    *,
    read_files: Iterable[Path] = (),
    write_dirs: Iterable[Path] = (),
    views: dict[str, Path] | None = None,
) -> duckdb.DuckDBPyConnection:
    """A fresh connection that can only touch the given files/directories.

    `views` maps a table name to a Parquet file; each becomes a view in schema main.
    """
    views = views or {}
    readable = [posix(p) for p in [*read_files, *views.values()]]
    writable = [posix(p) + "/" for p in write_dirs]
    conn = duckdb.connect(":memory:", config=dict(BASE_CONFIG))
    try:
        conn.execute(f"SET allowed_paths = [{', '.join(sql_string(p) for p in readable)}]")
        conn.execute(f"SET allowed_directories = [{', '.join(sql_string(p) for p in writable)}]")
        for name, path in views.items():
            conn.execute(
                f"CREATE VIEW main.{sql_ident(name)} AS "
                f"SELECT * FROM read_parquet({sql_string(posix(path))})"
            )
        conn.execute("SET enable_external_access = false")
        conn.execute("SET lock_configuration = true")
    except Exception:
        conn.close()
        raise
    return conn
