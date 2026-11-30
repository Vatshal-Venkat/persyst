from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import DB, AdminPrincipal, AnyPrincipal, CurrentPrincipal, Svc
from app.core.errors import AppError
from app.identity import schemas as s
from app.identity import service
from app.identity.cookies import REFRESH_COOKIE, clear_session_cookies, set_session_cookies
from app.identity.models import User
from app.tenancy.models import Tenant

auth_router = APIRouter(prefix="/auth", tags=["auth"])
me_router = APIRouter(prefix="/me", tags=["me"])
users_router = APIRouter(prefix="/users", tags=["users"])


def _session_out(
    response: Response, svc: Svc, user: User, tenant: Tenant, issued: service.IssuedSession
) -> s.SessionOut:
    set_session_cookies(
        response,
        svc.settings,
        access=issued.access_token,
        refresh=issued.refresh_token,
        csrf=issued.csrf_token,
    )
    return s.SessionOut(
        user=s.UserOut.model_validate(user),
        tenant=s.TenantOut.of(tenant.name, tenant.tenant_code),
        csrf_token=issued.csrf_token,
    )


# ---------------------------------------------------------------- auth (public)


@auth_router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    data: s.RegisterIn,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    db: DB,
    svc: Svc,
) -> s.SessionOut:
    """Register a company. Returns its new Tenant ID and signs the admin in."""
    user, tenant, issued = await service.register_company(
        db, data, request=request, svc=svc, background=background
    )
    return _session_out(response, svc, user, tenant, issued)


@auth_router.post("/login")
async def login(
    data: s.LoginIn, request: Request, response: Response, db: DB, svc: Svc
) -> s.SessionOut:
    user, tenant, issued = await service.login(db, data, request=request, svc=svc)
    return _session_out(response, svc, user, tenant, issued)


@auth_router.post("/refresh", response_model=s.SessionOut)
async def refresh(request: Request, response: Response, db: DB, svc: Svc) -> Any:
    try:
        user, tenant, issued = await service.refresh(
            db, request.cookies.get(REFRESH_COOKIE), request=request, svc=svc
        )
    except AppError as exc:
        failed = JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )
        clear_session_cookies(failed, svc.settings)
        return failed
    return _session_out(response, svc, user, tenant, issued)


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    principal: AnyPrincipal, request: Request, response: Response, db: DB, svc: Svc
) -> None:
    await service.logout(db, principal, request=request)
    clear_session_cookies(response, svc.settings)


@auth_router.post("/password/change", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    data: s.PasswordChangeIn, principal: AnyPrincipal, request: Request, db: DB
) -> None:
    await service.change_password(db, principal, data, request=request)


@auth_router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(
    data: s.ForgotPasswordIn, request: Request, background: BackgroundTasks, db: DB, svc: Svc
) -> s.AcceptedOut:
    await service.forgot_password(db, data, request=request, svc=svc, background=background)
    return s.AcceptedOut(detail="If that account exists, we've emailed a reset link.")


@auth_router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(data: s.ResetPasswordIn, request: Request, db: DB) -> None:
    await service.reset_password(db, data, request=request)


@auth_router.post("/tenant-id/forgot", status_code=status.HTTP_202_ACCEPTED)
async def forgot_tenant_id(
    data: s.ForgotTenantIdIn, request: Request, background: BackgroundTasks, db: DB, svc: Svc
) -> s.AcceptedOut:
    await service.forgot_tenant_id(db, data, request=request, svc=svc, background=background)
    return s.AcceptedOut(detail="If that email is registered, we've sent its Tenant ID(s).")


@auth_router.get("/invitations/{token}")
async def preview_invitation(token: str, db: DB) -> s.InvitePreviewOut:
    invitation, tenant = await service.preview_invitation(db, token)
    return s.InvitePreviewOut.model_validate(
        {
            "tenant": s.TenantOut.of(tenant.name, tenant.tenant_code),
            "email": invitation.email,
            "role": invitation.role,
            "expires_at": invitation.expires_at,
        }
    )


@auth_router.post("/invitations/accept", status_code=status.HTTP_201_CREATED)
async def accept_invitation(
    data: s.InviteAcceptIn, request: Request, response: Response, db: DB, svc: Svc
) -> s.SessionOut:
    user, tenant, issued = await service.accept_invitation(db, data, request=request, svc=svc)
    return _session_out(response, svc, user, tenant, issued)


# ---------------------------------------------------------------- me


@me_router.get("")
async def get_me(principal: AnyPrincipal) -> s.MeOut:
    """Works even when a password change is pending, so the UI can route to that screen."""
    return s.MeOut(
        user=s.UserOut.model_validate(principal.user),
        tenant=s.TenantOut.of(principal.tenant.name, principal.tenant.tenant_code),
    )


@me_router.patch("")
async def update_me(data: s.MeUpdateIn, principal: CurrentPrincipal, db: DB) -> s.UserOut:
    principal.user.full_name = data.full_name
    await db.commit()
    return s.UserOut.model_validate(principal.user)


# ---------------------------------------------------------------- users (admin)


@users_router.get("")
async def list_users(_: AdminPrincipal, db: DB) -> list[s.UserOut]:
    return [s.UserOut.model_validate(u) for u in await service.list_users(db)]


@users_router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    data: s.UserCreateIn, principal: AdminPrincipal, request: Request, db: DB
) -> s.UserOut:
    """Create a user directly with a temporary password (they must change it at first login)."""
    user = await service.create_user(db, principal, data, request=request)
    return s.UserOut.model_validate(user)


@users_router.patch("/{user_id}")
async def update_user(
    user_id: uuid.UUID, data: s.UserUpdateIn, principal: AdminPrincipal, request: Request, db: DB
) -> s.UserOut:
    user = await service.update_user(db, principal, user_id, data, request=request)
    return s.UserOut.model_validate(user)


@users_router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB
) -> None:
    await service.delete_user(db, principal, user_id, request=request)


@users_router.get("/invitations")
async def list_invitations(_: AdminPrincipal, db: DB) -> list[s.InvitationOut]:
    return [s.InvitationOut.model_validate(i) for i in await service.list_pending_invitations(db)]


@users_router.post("/invitations", status_code=status.HTTP_201_CREATED)
async def invite_user(
    data: s.InviteCreateIn,
    principal: AdminPrincipal,
    request: Request,
    background: BackgroundTasks,
    db: DB,
    svc: Svc,
) -> s.InvitationOut:
    invitation = await service.create_invitation(
        db, principal, data, request=request, svc=svc, background=background
    )
    return s.InvitationOut.model_validate(invitation)


@users_router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    invitation_id: uuid.UUID, principal: AdminPrincipal, request: Request, db: DB
) -> None:
    await service.revoke_invitation(db, principal, invitation_id, request=request)
