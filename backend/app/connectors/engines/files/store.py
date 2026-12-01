"""Where uploaded files live, and the names we give them.

Layout (invariant 10, keyed by tenant): `<root>/<tenant_id>/<source_id>/<table>.parquet`, plus a
small `<table>.json` sidecar (original filename and sheet) so discovery never needs the DB.
In AWS this becomes S3 `tenants/{tenant_id}/files/{source_id}/...`: add an S3 FileStore with
the same methods (`local_path` would download into a per-tenant cache dir).

Paths are always built from ids and sanitized table names, never from user filenames.
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.core.config import Settings

TABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# Names that could shadow DuckDB/Postgres catalog objects get a prefix.
_RESERVED_PREFIXES = ("duckdb_", "pg_", "sqlite_", "information_schema")


def sanitize_identifier(raw: str, *, fallback: str) -> str:
    """'Q3 Sales (EU).xlsx' -> 'q3_sales_eu_xlsx'; always matches TABLE_NAME."""
    name = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    if not name:
        name = fallback
    if name[0].isdigit() or name.startswith(_RESERVED_PREFIXES):
        name = f"t_{name}"
    return name[:63].rstrip("_") or fallback


def unique_name(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        suffix = f"_{n}"
        name = base[: 63 - len(suffix)] + suffix
        n += 1
    taken.add(name)
    return name


class FileStore(ABC):
    """Storage for a source's converted tables (one Parquet file per table)."""

    @staticmethod
    def key(tenant_id: uuid.UUID, source_id: uuid.UUID, table: str) -> str:
        if not TABLE_NAME.match(table):
            raise ValueError("invalid table name")
        return f"{tenant_id}/{source_id}/{table}.parquet"

    @abstractmethod
    def put(self, key: str, local_file: Path, meta: dict[str, Any]) -> None:
        """Move a finished Parquet file into place, with its sidecar metadata."""

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def delete_source(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> None: ...

    @abstractmethod
    def tables(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> dict[str, Path]:
        """table name -> local Parquet path, for this source only."""

    @abstractmethod
    def meta(self, key: str) -> dict[str, Any]: ...

    @abstractmethod
    def staging_dir(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> Path:
        """A fresh private scratch directory for one upload (caller removes it)."""


class LocalFileStore(FileStore):
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):  # defence in depth; keys come from ids
            raise ValueError("storage key escapes the storage root")
        return path

    def _source_dir(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> Path:
        return self._path(f"{uuid.UUID(str(tenant_id))}/{uuid.UUID(str(source_id))}")

    def put(self, key: str, local_file: Path, meta: dict[str, Any]) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
        local_file.replace(target)

    def delete(self, key: str) -> None:
        target = self._path(key)
        target.unlink(missing_ok=True)
        target.with_suffix(".json").unlink(missing_ok=True)

    def delete_source(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> None:
        shutil.rmtree(self._source_dir(tenant_id, source_id), ignore_errors=True)

    def tables(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> dict[str, Path]:
        directory = self._source_dir(tenant_id, source_id)
        if not directory.is_dir():
            return {}
        return {
            p.stem: p
            for p in sorted(directory.glob("*.parquet"))
            if p.is_file() and TABLE_NAME.match(p.stem)
        }

    def meta(self, key: str) -> dict[str, Any]:
        try:
            data = json.loads(self._path(key).with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def staging_dir(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> Path:
        path = self._source_dir(tenant_id, source_id) / ".staging" / uuid.uuid4().hex
        path.mkdir(parents=True)
        return path


def store_for(settings: Settings) -> FileStore:
    return LocalFileStore(settings.files_storage_dir)
