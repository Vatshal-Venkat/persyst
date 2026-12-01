from __future__ import annotations

import uuid

from fastapi import APIRouter, File, Request, UploadFile, status

from app.api.deps import DB, AdminPrincipal, Svc
from app.files import schemas as s
from app.files import service

router = APIRouter(prefix="/sources/{source_id}/files", tags=["connectors"])


@router.get("")
async def list_files(source_id: uuid.UUID, _: AdminPrincipal, db: DB) -> list[s.FileOut]:
    return await service.list_files(db, source_id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_file(
    source_id: uuid.UUID,
    principal: AdminPrincipal,
    request: Request,
    db: DB,
    svc: Svc,
    file: UploadFile = File(...),
) -> list[s.FileOut]:
    """Upload one .csv/.tsv/.xlsx file. Returns the table(s) it became."""
    return await service.upload_file(db, principal, source_id, file, request=request, svc=svc)


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    source_id: uuid.UUID,
    file_id: uuid.UUID,
    principal: AdminPrincipal,
    request: Request,
    db: DB,
    svc: Svc,
) -> None:
    """Remove the table and its stored data."""
    await service.delete_file(db, principal, source_id, file_id, request=request, svc=svc)
