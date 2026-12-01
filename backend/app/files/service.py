"""Uploads for CSV/Excel sources: store, convert to Parquet, record, refresh the schema.

The tenant always comes from the session (RLS scopes every query); paths are built from the
source's tenant_id/source_id and sanitized table names, never from the client's filename.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import uuid
from pathlib import Path, PurePosixPath

import structlog
from fastapi import Request, UploadFile
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import service as audit
from app.connectors.engines.files.convert import (
    CONTENT_TYPES,
    ConvertedTable,
    UploadRejected,
    convert,
    detect_kind,
)
from app.connectors.engines.files.engine import NAMESPACE
from app.connectors.engines.files.store import FileStore, store_for, unique_name
from app.core.errors import AppError, not_found
from app.files import schemas as s
from app.identity.principal import Principal
from app.identity.service import Services
from app.sources import service as sources
from app.sources.models import DataSource, ExposureObject, SourceFile

log = structlog.get_logger(__name__)

CHUNK = 1024 * 1024
MULTIPART_OVERHEAD = 64 * 1024
_STATUS = {"too_large": 413, "wrong_type": 415}


def clean_filename(raw: str | None) -> str:
    """Display name only (never used for paths): last path component, no control chars."""
    name = PurePosixPath((raw or "").replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:255] or "upload"


def _out(row: SourceFile, table: ConvertedTable | None = None) -> s.FileOut:
    return s.FileOut(
        id=row.id,
        filename=row.filename,
        table_name=row.table_name,
        path=f"{NAMESPACE}.{row.table_name}",
        sheet=row.sheet,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        created_at=row.created_at,
        rows=table.rows if table else None,
        columns=[s.FileColumnOut(name=n, type=t) for n, t in table.columns] if table else None,
    )


async def _files_source(db: AsyncSession, source_id: uuid.UUID) -> DataSource:
    source = await sources.get_source(db, source_id)  # RLS: other tenants' sources are 404
    if source.engine != "files":
        raise AppError(409, "not_a_file_source", "Files can only be added to an upload source.")
    return source


async def _table_names(db: AsyncSession, source_id: uuid.UUID) -> set[str]:
    return set(
        await db.scalars(select(SourceFile.table_name).where(SourceFile.source_id == source_id))
    )


async def _save_capped(upload: UploadFile, target: Path, max_bytes: int) -> int:
    size = 0
    with target.open("wb") as fh:
        while chunk := await upload.read(CHUNK):
            size += len(chunk)
            if size > max_bytes:
                raise UploadRejected("too_large", "The file is larger than the upload limit.")
            fh.write(chunk)
    if size == 0:
        raise UploadRejected("empty", "The file is empty.")
    return size


def _check_length(request: Request, max_bytes: int) -> None:
    """Reject oversized bodies before reading them (browsers always send Content-Length)."""
    raw = request.headers.get("content-length")
    if raw is None or not raw.isdigit():
        raise AppError(411, "length_required", "The upload needs a Content-Length header.")
    if int(raw) > max_bytes + MULTIPART_OVERHEAD:
        raise AppError(413, "too_large", "The file is larger than the upload limit.")


async def list_files(db: AsyncSession, source_id: uuid.UUID) -> list[s.FileOut]:
    await _files_source(db, source_id)
    rows = await db.scalars(
        select(SourceFile)
        .where(SourceFile.source_id == source_id)
        .order_by(SourceFile.created_at, SourceFile.table_name)
    )
    return [_out(r) for r in rows]


async def upload_file(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    upload: UploadFile,
    *,
    request: Request,
    svc: Services,
) -> list[s.FileOut]:
    max_bytes = svc.settings.files_max_upload_mb * 1024 * 1024
    _check_length(request, max_bytes)
    source = await _files_source(db, source_id)
    tenant_id, sid = source.tenant_id, source.id
    filename = clean_filename(upload.filename)
    await db.commit()  # don't hold a DB connection while converting

    store = store_for(svc.settings)
    staging = store.staging_dir(tenant_id, sid)
    stored: list[str] = []
    try:
        raw = staging / "upload.bin"
        size = await _save_capped(upload, raw, max_bytes)
        with raw.open("rb") as fh:
            head = fh.read(64 * 1024)
        kind = detect_kind(filename, head)
        raw = raw.replace(staging / f"upload.{kind}")  # openpyxl insists on the extension
        tables = await asyncio.to_thread(convert, raw, kind, filename, staging)

        await _files_source(db, source_id)  # still there?
        taken = await _table_names(db, source_id)
        created: list[tuple[SourceFile, ConvertedTable]] = []
        for table in tables:
            name = unique_name(table.base_name, taken)
            key = store.key(tenant_id, sid, name)
            await asyncio.to_thread(
                store.put, key, table.parquet, {"filename": filename, "sheet": table.sheet}
            )
            stored.append(key)
            row = SourceFile(
                tenant_id=tenant_id,
                source_id=sid,
                filename=filename,
                table_name=name,
                content_type=CONTENT_TYPES[kind],
                size_bytes=size,
                storage_key=key,
                sheet=table.sheet,
                created_by=principal.user.id,
            )
            db.add(row)
            created.append((row, table))
        audit.record(
            db,
            tenant_id=principal.tenant_id,
            action="source.file_uploaded",
            actor_id=principal.user.id,
            target_type="source",
            target_id=sid,
            details={
                "filename": filename[:120],
                "tables": [r.table_name for r, _ in created],
                "size_bytes": size,
            },
            request=request,
        )
        try:
            await db.commit()
        except IntegrityError:
            raise AppError(
                409, "upload_conflict", "Another upload used the same table name. Try again."
            ) from None
    except UploadRejected as exc:
        _remove(store, stored)
        raise AppError(_STATUS.get(exc.code, 422), exc.code, exc.message) from None
    except BaseException:
        _remove(store, stored)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    await _refresh(db, principal, source_id, request=request, svc=svc)
    return [_out(row, table) for row, table in created]


def _remove(store: FileStore, keys: list[str]) -> None:
    for key in keys:
        try:
            store.delete(key)
        except OSError:
            log.warning("files.cleanup_failed")


async def delete_file(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    file_id: uuid.UUID,
    *,
    request: Request,
    svc: Services,
) -> None:
    await _files_source(db, source_id)
    row = await db.scalar(
        select(SourceFile).where(SourceFile.id == file_id, SourceFile.source_id == source_id)
    )
    if row is None:
        raise not_found("File")
    key, table = row.storage_key, row.table_name
    await db.delete(row)
    # A later upload that reuses this table name must not inherit the old exposure.
    await db.execute(
        delete(ExposureObject).where(
            ExposureObject.source_id == source_id,
            ExposureObject.path == f"{NAMESPACE}.{table}",
        )
    )
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.file_deleted",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source_id,
        details={"filename": row.filename[:120], "table": table},
        request=request,
    )
    await db.commit()
    _remove(store_for(svc.settings), [key])
    await _refresh(db, principal, source_id, request=request, svc=svc)


async def _refresh(
    db: AsyncSession, principal: Principal, source_id: uuid.UUID, *, request: Request, svc: Services
) -> None:
    """Re-test + re-discover so the schema snapshot (and exposure/drift) matches the files."""
    try:
        await sources.test_source(db, principal, source_id, request=request, svc=svc)
    except AppError as exc:
        # The upload/delete itself succeeded; the admin can refresh again.
        log.warning("files.refresh_failed", code=exc.code)
