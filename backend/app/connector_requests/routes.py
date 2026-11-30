from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request, status

from app.api.deps import DB, AdminPrincipal, Svc
from app.connector_requests import service
from app.connector_requests.service import RequestCreateIn, RequestOut

router = APIRouter(prefix="/connector-requests", tags=["connectors"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_request(
    data: RequestCreateIn,
    principal: AdminPrincipal,
    request: Request,
    background: BackgroundTasks,
    db: DB,
    svc: Svc,
) -> RequestOut:
    """Ask for a tool Persyst doesn't support yet. The Persyst team is notified immediately."""
    req = await service.create_request(
        db, principal, data, request=request, svc=svc, background=background
    )
    return RequestOut.model_validate(req)


@router.get("")
async def list_requests(_: AdminPrincipal, db: DB) -> list[RequestOut]:
    return [RequestOut.model_validate(r) for r in await service.list_requests(db)]
