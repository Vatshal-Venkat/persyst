"""Platform admin console API (Persyst staff).

Runs on a separate DB role (persyst_platform) that cannot read tenant tables. Everything
cross-tenant goes through SECURITY DEFINER functions returning metadata only.
"""

from __future__ import annotations

import hmac
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SAFE_METHODS, Svc
from app.audit.service import client_ip
from app.connector_requests.models import ConnectorRequestGroup
from app.connectors import catalog as catalog_mod
from app.connectors.catalog import CatalogEntry, entry_for
from app.core import security
from app.core.email import Email
from app.core.errors import AppError, not_found, too_many_attempts
from app.db.base import utcnow
from app.platform.models import PlatformAdmin
from app.tenancy.codes import format_tenant_code

router = APIRouter(prefix="/platform", tags=["platform"])

PLATFORM_COOKIE = "persyst_platform"
PLATFORM_CSRF_COOKIE = "persyst_platform_csrf"
COOKIE_PATH = "/api/v1/platform"


async def get_platform_db(request: Request) -> AsyncIterator[AsyncSession]:
    platform_db = request.app.state.platform_db
    if platform_db is None:
        raise AppError(503, "platform_disabled", "The platform console is not configured.")
    async with platform_db.sessionmaker() as session:
        yield session


PDB = Annotated[AsyncSession, Depends(get_platform_db)]


async def require_platform_admin(request: Request, db: PDB, svc: Svc) -> PlatformAdmin:
    auth = request.headers.get("authorization", "")
    via_cookie = False
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    else:
        token = request.cookies.get(PLATFORM_COOKIE, "")
        via_cookie = bool(token)
    if not token:
        raise AppError(401, "not_authenticated", "Please sign in to the platform console.")
    admin_id = security.decode_platform_token(token, svc.settings)
    if via_cookie and request.method not in SAFE_METHODS:
        header = request.headers.get("x-csrf-token", "")
        cookie = request.cookies.get(PLATFORM_CSRF_COOKIE, "")
        if not header or not cookie or not hmac.compare_digest(header, cookie):
            raise AppError(403, "csrf_failed", "Missing or invalid CSRF token.")
    admin = await db.get(PlatformAdmin, admin_id)
    if admin is None or admin.status != "active":
        raise AppError(401, "invalid_token", "Please sign in to the platform console again.")
    return admin


Admin = Annotated[PlatformAdmin, Depends(require_platform_admin)]


# ---------------------------------------------------------------- auth


class PlatformLoginIn(BaseModel):
    # Plain string: a login only looks the address up; strict format checks would reject
    # internal domains (e.g. .local) that admins may legitimately use.
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class PlatformAdminOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str


class PlatformSessionOut(BaseModel):
    admin: PlatformAdminOut
    csrf_token: str


@router.post("/auth/login")
async def platform_login(
    data: PlatformLoginIn, request: Request, response: Response, db: PDB, svc: Svc
) -> PlatformSessionOut:
    email = data.email.strip().lower()
    if svc.limiter.hit(f"platform-login:{client_ip(request)}", 10, 60) or svc.limiter.hit(
        f"platform-login:{email}", 10, 900
    ):
        raise too_many_attempts()
    admin = await db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
    if admin is not None and admin.status == "active":
        ok = await anyio.to_thread.run_sync(
            security.verify_password, admin.password_hash, data.password
        )
    else:
        await anyio.to_thread.run_sync(security.dummy_verify, data.password)
        ok = False
    if not ok or admin is None:
        raise AppError(401, "invalid_credentials", "Invalid email or password.")
    admin.last_login_at = utcnow()
    await db.commit()

    token = security.create_platform_token(admin.id, svc.settings)
    csrf = security.new_csrf_token()
    common = {"secure": svc.settings.cookie_secure, "path": COOKIE_PATH}
    response.set_cookie(
        PLATFORM_COOKIE,
        token,
        max_age=svc.settings.platform_token_ttl_seconds,
        httponly=True,
        samesite="strict",
        **common,  # type: ignore[arg-type]
    )
    response.set_cookie(
        PLATFORM_CSRF_COOKIE,
        csrf,
        max_age=svc.settings.platform_token_ttl_seconds,
        httponly=False,
        samesite="strict",
        **common,  # type: ignore[arg-type]
    )
    return PlatformSessionOut(admin=PlatformAdminOut.model_validate(admin), csrf_token=csrf)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def platform_logout(response: Response, svc: Svc) -> None:
    for name in (PLATFORM_COOKIE, PLATFORM_CSRF_COOKIE):
        response.delete_cookie(name, path=COOKIE_PATH, secure=svc.settings.cookie_secure)


@router.get("/me")
async def platform_me(admin: Admin) -> PlatformAdminOut:
    return PlatformAdminOut.model_validate(admin)


# ---------------------------------------------------------------- tenants


class PlatformTenantOut(BaseModel):
    id: uuid.UUID
    tenant_id: str
    name: str
    status: str
    created_at: datetime
    user_count: int
    admin_count: int
    source_count: int
    connected_source_count: int


@router.get("/tenants")
async def list_tenants(_: Admin, db: PDB) -> list[PlatformTenantOut]:
    rows = await db.execute(text("SELECT * FROM persyst_platform_tenants()"))
    return [
        PlatformTenantOut(
            id=r.id,
            tenant_id=format_tenant_code(r.tenant_code),
            name=r.name,
            status=r.status,
            created_at=r.created_at,
            user_count=r.user_count,
            admin_count=r.admin_count,
            source_count=r.source_count,
            connected_source_count=r.connected_source_count,
        )
        for r in rows
    ]


async def _set_tenant_status(db: AsyncSession, tenant_id: uuid.UUID, new_status: str) -> None:
    found = await db.scalar(
        text("SELECT persyst_platform_set_tenant_status(:id, :s)"),
        {"id": tenant_id, "s": new_status},
    )
    if not found:
        raise not_found("Tenant")
    await db.commit()


@router.post("/tenants/{tenant_id}/suspend", status_code=status.HTTP_204_NO_CONTENT)
async def suspend_tenant(tenant_id: uuid.UUID, _: Admin, db: PDB) -> None:
    """Blocks logins and ends every active session of that company."""
    await _set_tenant_status(db, tenant_id, "suspended")


@router.post("/tenants/{tenant_id}/reactivate", status_code=status.HTTP_204_NO_CONTENT)
async def reactivate_tenant(tenant_id: uuid.UUID, _: Admin, db: PDB) -> None:
    await _set_tenant_status(db, tenant_id, "active")


# ---------------------------------------------------------------- connector requests

GroupStatus = Literal["requested", "planned", "in_progress", "available", "declined"]


class RequestGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    group_key: str
    display_name: str
    request_count: int
    status: str
    internal_notes: str | None
    preset_id: str | None
    created_at: datetime
    updated_at: datetime


class GroupRequestOut(BaseModel):
    id: uuid.UUID
    tenant_id: str
    tenant_name: str
    tool_name: str
    docs_url: str | None
    use_case: str | None
    urgency: str
    using_workaround: bool
    status: str
    created_at: datetime


class RequestGroupDetailOut(RequestGroupOut):
    requests: list[GroupRequestOut]


class RequestGroupUpdateIn(BaseModel):
    status: GroupStatus | None = None
    decline_reason: str | None = Field(default=None, max_length=1000)
    preset_id: str | None = Field(default=None, max_length=64)
    internal_notes: str | None = Field(default=None, max_length=5000)


@router.get("/connector-requests")
async def list_request_groups(_: Admin, db: PDB) -> list[RequestGroupOut]:
    """Most-requested first."""
    groups = await db.scalars(
        select(ConnectorRequestGroup).order_by(
            ConnectorRequestGroup.request_count.desc(), ConnectorRequestGroup.updated_at.desc()
        )
    )
    return [RequestGroupOut.model_validate(g) for g in groups]


async def _group_detail(db: AsyncSession, key: str) -> RequestGroupDetailOut:
    group = await db.get(ConnectorRequestGroup, key, populate_existing=True)
    if group is None:
        raise not_found("Request group")
    rows = await db.execute(text("SELECT * FROM persyst_platform_requests(:k)"), {"k": key})
    return RequestGroupDetailOut(
        **RequestGroupOut.model_validate(group).model_dump(),
        requests=[
            GroupRequestOut(
                id=r.id,
                tenant_id=format_tenant_code(r.tenant_code),
                tenant_name=r.tenant_name,
                tool_name=r.tool_name,
                docs_url=r.docs_url,
                use_case=r.use_case,
                urgency=r.urgency,
                using_workaround=r.using_workaround,
                status=r.status,
                created_at=r.created_at,
            )
            for r in rows
        ],
    )


@router.get("/connector-requests/{group_key}")
async def get_request_group(group_key: str, _: Admin, db: PDB) -> RequestGroupDetailOut:
    return await _group_detail(db, group_key)


_STATUS_COPY = {
    "planned": ("{tool} is planned", "We've added {tool} to our roadmap."),
    "in_progress": ("We're building {tool}", "Work on the {tool} connector has started."),
    "available": ("{tool} is now available", "You can connect {tool} from the catalog now."),
    "declined": ("Update on your {tool} request", "We won't be adding {tool} for now."),
    "requested": ("{tool} request reopened", "Your request for {tool} is open again."),
}


@router.patch("/connector-requests/{group_key}")
async def update_request_group(
    group_key: str,
    data: RequestGroupUpdateIn,
    _: Admin,
    background: BackgroundTasks,
    db: PDB,
    svc: Svc,
) -> RequestGroupDetailOut:
    group = await db.get(ConnectorRequestGroup, group_key)
    if group is None:
        raise not_found("Request group")
    if data.preset_id is not None and data.preset_id not in catalog_mod.presets():
        raise AppError(422, "unknown_preset", "That preset doesn't exist.")
    if data.internal_notes is not None:
        group.internal_notes = data.internal_notes
        await db.flush()

    if data.status is not None and data.status != group.status:
        tool = group.display_name
        title, body = (part.format(tool=tool) for part in _STATUS_COPY[data.status])
        if data.status == "declined" and data.decline_reason:
            body = f"{body} {data.decline_reason}"
        link = "/connectors/new" if data.status == "available" else "/connectors/requests"
        recipients = (
            await db.execute(
                text(
                    "SELECT * FROM persyst_platform_set_group_status("
                    ":g, :s, :r, :p, :title, :body, :link)"
                ),
                {
                    "g": group_key,
                    "s": data.status,
                    "r": data.decline_reason,
                    "p": data.preset_id,
                    "title": title,
                    "body": body,
                    "link": link,
                },
            )
        ).all()
        await db.commit()
        app_url = svc.settings.public_app_url
        for r in recipients:
            background.add_task(
                svc.email.send,
                Email(to=r.email, subject=title, body=f"{body}\n\n{app_url}{link}\n"),
            )
    else:
        await db.commit()
    return await _group_detail(db, group_key)


# ---------------------------------------------------------------- catalog


@router.get("/catalog")
async def platform_catalog(_: Admin) -> list[CatalogEntry]:
    """All presets including hidden ones."""
    presets = sorted(catalog_mod.presets().values(), key=lambda p: (p.order, p.name))
    return [entry_for(p) for p in presets]
