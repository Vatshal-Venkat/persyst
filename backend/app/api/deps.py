"""Shared FastAPI dependencies: DB session, services, and the authenticated principal."""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import decode_access_token
from app.db.base import utcnow
from app.db.session import bind_tenant
from app.identity.cookies import ACCESS_COOKIE, CSRF_COOKIE, CSRF_HEADER
from app.identity.models import AuthSession, User
from app.identity.principal import Principal
from app.identity.service import Services
from app.tenancy.models import Tenant

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_services(request: Request) -> Services:
    state = request.app.state
    return Services(
        settings=state.settings,
        limiter=state.limiter,
        email=state.email,
        notifier=state.notifier,
        box=state.secret_box,
    )


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.sessionmaker() as session:
        yield session  # closing rolls back anything not explicitly committed


DB = Annotated[AsyncSession, Depends(get_db)]
Svc = Annotated[Services, Depends(get_services)]


async def _authenticate(request: Request, db: DB) -> Principal:
    settings = get_settings(request)
    token: str | None = None
    via_cookie = False
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    else:
        token = request.cookies.get(ACCESS_COOKIE)
        via_cookie = token is not None
    if not token:
        raise AppError(401, "not_authenticated", "Please sign in.")

    claims = decode_access_token(token, settings)

    if via_cookie and request.method not in SAFE_METHODS:
        header = request.headers.get(CSRF_HEADER, "")
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if not header or not cookie or not hmac.compare_digest(header, cookie):
            raise AppError(403, "csrf_failed", "Missing or invalid CSRF token.")

    await bind_tenant(db, claims.tenant_id)
    row = (
        await db.execute(
            select(User, Tenant, AuthSession)
            .join(Tenant, Tenant.id == User.tenant_id)
            .join(AuthSession, AuthSession.user_id == User.id)
            .where(User.id == claims.user_id, AuthSession.id == claims.session_id)
        )
    ).one_or_none()
    if row is None:
        raise AppError(401, "invalid_token", "Your session has expired. Please sign in again.")
    user, tenant, session = row
    if session.revoked_at is not None or session.expires_at <= utcnow():
        raise AppError(401, "session_ended", "Your session has ended. Please sign in again.")
    if user.status != "active":
        raise AppError(401, "account_disabled", "This account is disabled.")
    if tenant.status != "active":
        raise AppError(403, "tenant_suspended", "This company's account is suspended.")
    return Principal(user=user, tenant=tenant, session_id=session.id, via_cookie=via_cookie)


async def principal_allowing_password_change(
    principal: Annotated[Principal, Depends(_authenticate)],
) -> Principal:
    return principal


async def current_principal(
    principal: Annotated[Principal, Depends(_authenticate)],
) -> Principal:
    if principal.user.must_change_password:
        raise AppError(
            403, "password_change_required", "Please set a new password before continuing."
        )
    return principal


async def require_admin(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    if not principal.is_admin:
        raise AppError(403, "forbidden", "Only company admins can do this.")
    return principal


AnyPrincipal = Annotated[Principal, Depends(principal_allowing_password_change)]
CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
