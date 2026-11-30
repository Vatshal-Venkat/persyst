from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.api.deps import DB, AdminPrincipal
from app.audit.models import AuditEvent

router = APIRouter(prefix="/audit-events", tags=["audit"])


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_type: str
    actor_id: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: uuid.UUID | None
    details: dict[str, Any]
    ip: str | None
    created_at: datetime


@router.get("")
async def list_audit_events(
    _: AdminPrincipal,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: datetime | None = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
) -> list[AuditEventOut]:
    """Newest first. Page with `before=<created_at of the last item>`."""
    stmt = select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(limit)
    if before is not None:
        stmt = stmt.where(AuditEvent.created_at < before)
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    return [AuditEventOut.model_validate(e) for e in await db.scalars(stmt)]
