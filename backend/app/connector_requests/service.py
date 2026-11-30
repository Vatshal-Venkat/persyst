"""'Request a connector': record the request, roll it up across tenants, tell our team."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import BackgroundTasks, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import service as audit
from app.connector_requests.models import ConnectorRequest
from app.connectors import catalog
from app.core.errors import AppError, too_many_attempts
from app.identity.principal import Principal
from app.identity.service import Services
from app.tenancy.codes import format_tenant_code

REQUESTS_PER_TENANT_PER_HOUR = 20


class RequestCreateIn(BaseModel):
    tool_name: str = Field(min_length=2, max_length=120)
    docs_url: str | None = Field(default=None, max_length=500)
    use_case: str | None = Field(default=None, max_length=2000)
    urgency: Literal["low", "normal", "high"] = "normal"
    using_workaround: bool = False

    @field_validator("tool_name")
    @classmethod
    def _name(cls, value: str) -> str:
        v = " ".join(value.split())
        if not group_key(v):
            raise ValueError("enter the tool's name")
        return v

    @field_validator("docs_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        if value and not re.match(r"^https?://\S+$", value.strip()):
            raise ValueError("must be an http(s) URL")
        return value.strip() if value else None


class RequestOut(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    tool_name: str
    docs_url: str | None
    use_case: str | None
    urgency: str
    using_workaround: bool
    status: str
    decline_reason: str | None
    resolved_preset_id: str | None
    created_at: datetime
    updated_at: datetime


def group_key(tool_name: str) -> str:
    """'Zendesk', 'zendesk ', 'Zen-desk' -> 'zendesk' (groups requests across tenants)."""
    return re.sub(r"[^a-z0-9]+", "", tool_name.lower())[:120]


def _available_preset(key: str) -> str | None:
    for preset in catalog.presets().values():
        if preset.status in ("available", "beta") and key in (
            group_key(preset.id),
            group_key(preset.name),
        ):
            return preset.name
    return None


async def create_request(
    db: AsyncSession,
    principal: Principal,
    data: RequestCreateIn,
    *,
    request: Request,
    svc: Services,
    background: BackgroundTasks,
) -> ConnectorRequest:
    if svc.limiter.hit(f"conn-req:{principal.tenant_id}", REQUESTS_PER_TENANT_PER_HOUR, 3600):
        raise too_many_attempts()
    key = group_key(data.tool_name)
    available = _available_preset(key)
    if available:
        raise AppError(
            409,
            "connector_available",
            f"{available} is already available. Add it from the catalog.",
        )

    row = (
        await db.execute(
            text("SELECT request_count, status FROM persyst_bump_request_group(:k, :d)"),
            {"k": key, "d": data.tool_name},
        )
    ).one()
    req = ConnectorRequest(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        tool_name=data.tool_name,
        group_key=key,
        docs_url=data.docs_url,
        use_case=data.use_case,
        urgency=data.urgency,
        using_workaround=data.using_workaround,
        status=row.status if row.status in ("planned", "in_progress") else "requested",
        requested_by=principal.user.id,
    )
    db.add(req)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="connector.requested",
        actor_id=principal.user.id,
        target_type="connector_request",
        target_id=req.id,
        details={"tool": data.tool_name},
        request=request,
    )
    await db.flush()
    await db.commit()

    lines = [
        f"Company: {principal.tenant.name} ({format_tenant_code(principal.tenant.tenant_code)})",
        f"Requested by: {principal.user.username}",
        f"Urgency: {data.urgency}",
        f"Requests for this tool so far: {row.request_count}",
    ]
    if data.docs_url:
        lines.append(f"Docs: {data.docs_url}")
    if data.use_case:
        lines.append(f"Use case: {data.use_case[:500]}")
    if data.using_workaround:
        lines.append("They've connected it as a custom connector in the meantime.")
    background.add_task(svc.notifier.notify, f"Connector request: {data.tool_name}", lines)
    return req


async def list_requests(db: AsyncSession) -> list[ConnectorRequest]:
    return list(
        await db.scalars(select(ConnectorRequest).order_by(ConnectorRequest.created_at.desc()))
    )
