from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, status

from app.api.deps import DB, AdminPrincipal, CurrentPrincipal, Svc
from app.connectors import catalog as catalog_mod
from app.sources import schemas as s
from app.sources import service

catalog_router = APIRouter(prefix="/catalog", tags=["connectors"])
router = APIRouter(prefix="/sources", tags=["connectors"])


@catalog_router.get("")
async def get_catalog(_: CurrentPrincipal, svc: Svc) -> s.CatalogOut:
    """Every connector type with its form schemas, plus the egress IPs to allowlist."""
    return s.CatalogOut(egress_ips=svc.settings.egress_ips, entries=catalog_mod.catalog())


@router.get("")
async def list_sources(principal: CurrentPrincipal, db: DB) -> list[s.SourceSummaryOut]:
    """Admins see every source; members see connected sources they may use."""
    return [
        s.SourceSummaryOut(
            id=src.id,
            name=src.name,
            description=src.description,
            preset_id=src.preset_id,
            engine=src.engine,
            status=src.status,
        )
        for src in await service.list_sources(db, principal)
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_source(
    data: s.SourceCreateIn, principal: AdminPrincipal, request: Request, db: DB, svc: Svc
) -> s.SourceOut:
    source = await service.create_source(db, principal, data, request=request, svc=svc)
    return await service.to_out(db, source)


@router.get("/{source_id}")
async def get_source(source_id: uuid.UUID, _: AdminPrincipal, db: DB) -> s.SourceOut:
    return await service.to_out(db, await service.get_source(db, source_id))


@router.patch("/{source_id}")
async def update_source(
    source_id: uuid.UUID,
    data: s.SourceUpdateIn,
    principal: AdminPrincipal,
    request: Request,
    db: DB,
) -> s.SourceOut:
    source = await service.update_source(db, principal, source_id, data, request=request)
    return await service.to_out(db, source)


@router.put("/{source_id}/secret")
async def replace_secret(
    source_id: uuid.UUID,
    data: s.SecretUpdateIn,
    principal: AdminPrincipal,
    request: Request,
    db: DB,
    svc: Svc,
) -> s.SourceOut:
    """Write-only: credentials are never returned by any endpoint."""
    source = await service.replace_secret(db, principal, source_id, data, request=request, svc=svc)
    return await service.to_out(db, source)


@router.post("/{source_id}/test")
async def test_source(
    source_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB, svc: Svc
) -> s.TestResultOut:
    """Staged connection test. On success the schema is discovered too."""
    source, report = await service.test_source(db, principal, source_id, request=request, svc=svc)
    return s.TestResultOut(source=await service.to_out(db, source), report=report)


@router.post("/{source_id}/schema/refresh")
async def refresh_schema(
    source_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB, svc: Svc
) -> s.SchemaOut:
    await service.refresh_schema(db, principal, source_id, request=request, svc=svc)
    return await service.get_schema(db, source_id)


@router.get("/{source_id}/schema")
async def get_schema(source_id: uuid.UUID, _: AdminPrincipal, db: DB) -> s.SchemaOut:
    """Discovered objects merged with what's exposed, for the 'Choose data' tree."""
    return await service.get_schema(db, source_id)


@router.put("/{source_id}/exposure")
async def set_exposure(
    source_id: uuid.UUID, data: s.ExposureIn, principal: AdminPrincipal, request: Request, db: DB
) -> s.SchemaOut:
    return await service.set_exposure(db, principal, source_id, data, request=request)


@router.get("/{source_id}/access")
async def get_access(source_id: uuid.UUID, _: AdminPrincipal, db: DB) -> s.AccessOut:
    return await service.get_access(db, source_id)


@router.put("/{source_id}/access")
async def set_access(
    source_id: uuid.UUID, data: s.AccessIn, principal: AdminPrincipal, request: Request, db: DB
) -> s.AccessOut:
    return await service.set_access(db, principal, source_id, data, request=request)


@router.post("/{source_id}/disable")
async def disable_source(
    source_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB
) -> s.SourceOut:
    source = await service.set_enabled(db, principal, source_id, False, request=request)
    return await service.to_out(db, source)


@router.post("/{source_id}/enable")
async def enable_source(
    source_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB
) -> s.SourceOut:
    source = await service.set_enabled(db, principal, source_id, True, request=request)
    return await service.to_out(db, source)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(
    source_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB, svc: Svc
) -> None:
    await service.delete_source(db, principal, source_id, request=request, svc=svc)
