"""Identity flows: registration, login, sessions, recovery, invitations, user management.

Every function that writes commits explicitly before returning, so a response is only sent
after its effects are durable.
"""

from __future__ import annotations

import hmac
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import anyio
from fastapi import BackgroundTasks, Request
from sqlalchemy import Row, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import service as audit
from app.audit.service import client_ip
from app.core import security
from app.core.config import Settings
from app.core.email import EmailSender
from app.core.errors import AppError, not_found, too_many_attempts
from app.core.notify import TeamNotifier
from app.core.ratelimit import RateLimiter
from app.db.base import utcnow
from app.db.session import bind_tenant
from app.identity import emails
from app.identity import schemas as s
from app.identity.models import ROLE_ADMIN, AuthSession, Invitation, PasswordReset, User
from app.identity.principal import Principal
from app.sources.keyring import SecretBox
from app.tenancy.codes import format_tenant_code, generate_tenant_code, normalize_tenant_code
from app.tenancy.models import Tenant


@dataclass(frozen=True)
class Services:
    settings: Settings
    limiter: RateLimiter
    email: EmailSender
    notifier: TeamNotifier
    box: SecretBox


@dataclass(frozen=True)
class IssuedSession:
    access_token: str
    refresh_token: str
    csrf_token: str


INVALID_LOGIN = AppError(401, "invalid_credentials", "Invalid Tenant ID, username or password.")
INVALID_REFRESH = AppError(
    401, "invalid_refresh", "Your session has expired. Please sign in again."
)
INVALID_INVITE = AppError(
    400, "invalid_invitation", "This invitation link is invalid or has expired."
)
INVALID_RESET = AppError(400, "invalid_reset_token", "This reset link is invalid or has expired.")


# ---------------------------------------------------------------- helpers


async def _hash(password: str) -> str:
    return await anyio.to_thread.run_sync(security.hash_password, password)


async def _verify(password_hash: str, password: str) -> bool:
    return await anyio.to_thread.run_sync(security.verify_password, password_hash, password)


async def _dummy_verify(password: str) -> None:
    await anyio.to_thread.run_sync(security.dummy_verify, password)


def _limit(svc: Services, key: str, limit: int, window: float) -> None:
    if svc.limiter.hit(key, limit, window):
        raise too_many_attempts()


def _constraint_name(exc: IntegrityError) -> str:
    orig: Any = exc.orig
    cause = getattr(orig, "__cause__", None)
    return str(getattr(cause, "constraint_name", None) or getattr(orig, "constraint_name", ""))


async def _resolve_tenant(db: AsyncSession, code: str) -> Row[Any] | None:
    result = await db.execute(
        text("SELECT id, status, name FROM persyst_resolve_tenant(:code)"), {"code": code}
    )
    return result.first()


def _start_session(
    db: AsyncSession, user: User, request: Request, settings: Settings
) -> IssuedSession:
    session_id = uuid.uuid4()
    refresh_token, refresh_hash = security.make_compound_token(user.tenant_id, session_id)
    db.add(
        AuthSession(
            id=session_id,
            tenant_id=user.tenant_id,
            user_id=user.id,
            refresh_token_hash=refresh_hash,
            user_agent=request.headers.get("user-agent", "")[:500] or None,
            ip=client_ip(request),
            expires_at=utcnow() + timedelta(seconds=settings.refresh_token_ttl_seconds),
        )
    )
    access = security.create_access_token(
        user_id=user.id,
        tenant_id=user.tenant_id,
        session_id=session_id,
        role=user.role,
        settings=settings,
    )
    return IssuedSession(access, refresh_token, security.new_csrf_token())


async def _revoke_user_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, except_session: uuid.UUID | None = None
) -> None:
    stmt = update(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
    )
    if except_session is not None:
        stmt = stmt.where(AuthSession.id != except_session)
    await db.execute(stmt.values(revoked_at=utcnow()).execution_options(synchronize_session=False))


async def _active_admins_other_than(db: AsyncSession, user_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == ROLE_ADMIN, User.status == "active", User.id != user_id)
    )
    return int(count or 0)


async def _insert_user(db: AsyncSession, user: User) -> None:
    try:
        async with db.begin_nested():
            db.add(user)
            await db.flush()
    except IntegrityError as exc:
        name = _constraint_name(exc)
        if "username" in name:
            raise AppError(409, "username_taken", "That username is already taken.") from None
        if "email" in name:
            raise AppError(409, "email_in_use", "A user with that email already exists.") from None
        raise


# ---------------------------------------------------------------- registration & login


async def register_company(
    db: AsyncSession,
    data: s.RegisterIn,
    *,
    request: Request,
    svc: Services,
    background: BackgroundTasks,
) -> tuple[User, Tenant, IssuedSession]:
    settings = svc.settings
    _limit(svc, f"signup-ip:{client_ip(request)}", settings.signup_ip_limit_per_hour, 3600)
    if settings.signup_mode == "invite_code" and not any(
        hmac.compare_digest((data.invite_code or "").encode(), code.encode())
        for code in settings.signup_invite_codes
    ):
        raise AppError(403, "signup_closed", "Registration requires a valid invite code.")
    security.ensure_password_policy(data.password, data.username)
    password_hash = await _hash(data.password)

    tenant_id = uuid.uuid4()
    await bind_tenant(db, tenant_id)

    tenant: Tenant | None = None
    for _ in range(5):  # Tenant ID collisions are ~impossible, but retry anyway.
        candidate = Tenant(
            id=tenant_id,
            tenant_code=generate_tenant_code(),
            name=data.company_name,
            settings={"quota_tokens_month": settings.default_monthly_token_quota},
        )
        try:
            async with db.begin_nested():
                db.add(candidate)
                await db.flush()
        except IntegrityError as exc:
            if "tenant_code" in _constraint_name(exc):
                continue
            raise
        tenant = candidate
        break
    if tenant is None:
        raise AppError(503, "tenant_id_unavailable", "Please try again.")

    user = User(
        tenant_id=tenant_id,
        username=data.username,
        email=data.email,
        full_name=data.full_name,
        password_hash=password_hash,
        role=ROLE_ADMIN,
    )
    await _insert_user(db, user)
    issued = _start_session(db, user, request, settings)
    audit.record(
        db,
        tenant_id=tenant_id,
        action="tenant.registered",
        actor_id=user.id,
        target_type="tenant",
        target_id=tenant_id,
        details={"company_name": tenant.name, "admin_username": user.username},
        request=request,
    )
    await db.commit()

    background.add_task(
        svc.email.send,
        emails.welcome(
            user.email, user.full_name, tenant.name, tenant.tenant_code, settings.public_app_url
        ),
    )
    background.add_task(
        svc.notifier.notify,
        "New Persyst company registered",
        [f"Company: {tenant.name}", f"Tenant ID: {format_tenant_code(tenant.tenant_code)}"],
    )
    return user, tenant, issued


async def login(
    db: AsyncSession, data: s.LoginIn, *, request: Request, svc: Services
) -> tuple[User, Tenant, IssuedSession]:
    settings = svc.settings
    _limit(svc, f"login-ip:{client_ip(request)}", settings.login_ip_limit_per_minute, 60)

    code = normalize_tenant_code(data.tenant_id)
    username = data.username.strip().lower()
    # Keyed on what was typed, so unknown tenants/usernames lock out exactly like real ones.
    fail_key = f"login-fail:{code or data.tenant_id.strip().upper()}:{username}"
    window = settings.login_failure_window_seconds
    if svc.limiter.count(fail_key, window) >= settings.login_max_failures:
        raise too_many_attempts()

    tenant_row = await _resolve_tenant(db, code) if code else None
    user: User | None = None
    if tenant_row is not None and tenant_row.status == "active":
        await bind_tenant(db, tenant_row.id)
        user = await db.scalar(select(User).where(User.username == username))

    if user is not None and user.status == "active":
        ok = await _verify(user.password_hash, data.password)
    else:
        await _dummy_verify(data.password)
        ok = False

    if not ok:
        svc.limiter.hit(fail_key, settings.login_max_failures, window)
        if tenant_row is not None and tenant_row.status == "active":
            audit.record(
                db,
                tenant_id=tenant_row.id,
                action="auth.login_failed",
                actor_type="anonymous",
                details={"username": username},
                request=request,
            )
            await db.commit()
        raise INVALID_LOGIN

    assert user is not None and tenant_row is not None  # noqa: S101 (narrowing)
    svc.limiter.reset(fail_key)
    if security.password_needs_rehash(user.password_hash):
        user.password_hash = await _hash(data.password)
    user.last_login_at = utcnow()
    tenant = await db.get(Tenant, tenant_row.id)
    if tenant is None:
        raise INVALID_LOGIN
    issued = _start_session(db, user, request, settings)
    audit.record(db, tenant_id=tenant.id, action="auth.login", actor_id=user.id, request=request)
    await db.commit()
    return user, tenant, issued


async def refresh(
    db: AsyncSession, raw_token: str | None, *, request: Request, svc: Services
) -> tuple[User, Tenant, IssuedSession]:
    settings = svc.settings
    parsed = security.parse_compound_token(raw_token or "")
    if parsed is None or raw_token is None:
        raise INVALID_REFRESH
    tenant_id, session_id = parsed
    await bind_tenant(db, tenant_id)
    sess = await db.get(AuthSession, session_id)
    if sess is None or sess.revoked_at is not None:
        raise INVALID_REFRESH
    if not security.token_matches(raw_token, sess.refresh_token_hash):
        # A previously rotated token was replayed: assume theft, kill the session.
        sess.revoked_at = utcnow()
        audit.record(
            db,
            tenant_id=tenant_id,
            action="auth.refresh_reuse_detected",
            actor_type="system",
            target_type="auth_session",
            target_id=sess.id,
            request=request,
        )
        await db.commit()
        raise INVALID_REFRESH
    if sess.expires_at <= utcnow():
        raise INVALID_REFRESH

    user = await db.get(User, sess.user_id)
    tenant = await db.get(Tenant, tenant_id)
    if user is None or tenant is None or user.status != "active" or tenant.status != "active":
        raise INVALID_REFRESH

    new_refresh, new_hash = security.make_compound_token(tenant_id, session_id)
    sess.refresh_token_hash = new_hash
    sess.last_used_at = utcnow()
    sess.expires_at = utcnow() + timedelta(seconds=settings.refresh_token_ttl_seconds)
    access = security.create_access_token(
        user_id=user.id,
        tenant_id=tenant_id,
        session_id=session_id,
        role=user.role,
        settings=settings,
    )
    await db.commit()
    return user, tenant, IssuedSession(access, new_refresh, security.new_csrf_token())


async def logout(db: AsyncSession, principal: Principal, *, request: Request) -> None:
    sess = await db.get(AuthSession, principal.session_id)
    if sess is not None and sess.revoked_at is None:
        sess.revoked_at = utcnow()
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="auth.logout",
        actor_id=principal.user.id,
        request=request,
    )
    await db.commit()


# ---------------------------------------------------------------- passwords & recovery


async def change_password(
    db: AsyncSession, principal: Principal, data: s.PasswordChangeIn, *, request: Request
) -> None:
    user = principal.user
    if not await _verify(user.password_hash, data.current_password):
        raise AppError(400, "invalid_password", "Your current password is incorrect.")
    security.ensure_password_policy(data.new_password, user.username)
    if data.new_password == data.current_password:
        raise AppError(422, "weak_password", "Choose a password you haven't used here before.")
    user.password_hash = await _hash(data.new_password)
    user.must_change_password = False
    await _revoke_user_sessions(db, user.id, except_session=principal.session_id)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="auth.password_changed",
        actor_id=user.id,
        target_type="user",
        target_id=user.id,
        request=request,
    )
    await db.commit()


async def forgot_password(
    db: AsyncSession,
    data: s.ForgotPasswordIn,
    *,
    request: Request,
    svc: Services,
    background: BackgroundTasks,
) -> None:
    """Always 'succeeds' from the caller's point of view (no account enumeration)."""
    settings = svc.settings
    _limit(svc, f"recovery-ip:{client_ip(request)}", settings.recovery_ip_limit_per_hour, 3600)
    code = normalize_tenant_code(data.tenant_id)
    row = await _resolve_tenant(db, code) if code else None
    if row is None or row.status != "active":
        return
    await bind_tenant(db, row.id)
    ident = data.username_or_email.strip().lower()
    user = await db.scalar(
        select(User).where((User.username == ident) | (User.email == ident)).limit(1)
    )
    if user is None or user.status != "active":
        await db.rollback()
        return

    reset_id = uuid.uuid4()
    token, token_hash = security.make_compound_token(row.id, reset_id)
    db.add(
        PasswordReset(
            id=reset_id,
            tenant_id=row.id,
            user_id=user.id,
            token_hash=token_hash,
            expires_at=utcnow() + timedelta(seconds=settings.password_reset_ttl_seconds),
        )
    )
    audit.record(
        db,
        tenant_id=row.id,
        action="auth.password_reset_requested",
        actor_type="anonymous",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    await db.commit()
    link = f"{settings.public_app_url}/reset-password?token={token}"
    background.add_task(
        svc.email.send,
        emails.password_reset(
            user.email, row.name, link, settings.password_reset_ttl_seconds // 60
        ),
    )


async def reset_password(db: AsyncSession, data: s.ResetPasswordIn, *, request: Request) -> None:
    parsed = security.parse_compound_token(data.token)
    if parsed is None:
        raise INVALID_RESET
    tenant_id, reset_id = parsed
    await bind_tenant(db, tenant_id)
    reset = await db.get(PasswordReset, reset_id)
    if (
        reset is None
        or reset.used_at is not None
        or reset.expires_at <= utcnow()
        or not security.token_matches(data.token, reset.token_hash)
    ):
        raise INVALID_RESET
    user = await db.get(User, reset.user_id)
    if user is None or user.status != "active":
        raise INVALID_RESET
    security.ensure_password_policy(data.new_password, user.username)
    user.password_hash = await _hash(data.new_password)
    user.must_change_password = False
    reset.used_at = utcnow()
    await _revoke_user_sessions(db, user.id)
    audit.record(
        db,
        tenant_id=tenant_id,
        action="auth.password_reset",
        actor_type="anonymous",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    await db.commit()


async def forgot_tenant_id(
    db: AsyncSession,
    data: s.ForgotTenantIdIn,
    *,
    request: Request,
    svc: Services,
    background: BackgroundTasks,
) -> None:
    settings = svc.settings
    _limit(svc, f"recovery-ip:{client_ip(request)}", settings.recovery_ip_limit_per_hour, 3600)
    result = await db.execute(
        text("SELECT tenant_code, tenant_name FROM persyst_tenant_codes_for_email(:email)"),
        {"email": data.email},
    )
    rows = [(r.tenant_code, r.tenant_name) for r in result]
    await db.rollback()
    if rows:
        background.add_task(
            svc.email.send, emails.tenant_ids(data.email, rows, settings.public_app_url)
        )


# ---------------------------------------------------------------- invitations


async def create_invitation(
    db: AsyncSession,
    principal: Principal,
    data: s.InviteCreateIn,
    *,
    request: Request,
    svc: Services,
    background: BackgroundTasks,
) -> Invitation:
    settings = svc.settings
    if await db.scalar(select(User.id).where(User.email == data.email)):
        raise AppError(409, "email_in_use", "A user with that email already exists.")
    # Re-inviting replaces any pending invitation for the same email.
    await db.execute(
        update(Invitation)
        .where(
            Invitation.email == data.email,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    invite_id = uuid.uuid4()
    token, token_hash = security.make_compound_token(principal.tenant_id, invite_id)
    invitation = Invitation(
        id=invite_id,
        tenant_id=principal.tenant_id,
        email=data.email,
        role=data.role,
        token_hash=token_hash,
        invited_by=principal.user.id,
        expires_at=utcnow() + timedelta(seconds=settings.invite_ttl_seconds),
    )
    db.add(invitation)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="user.invited",
        actor_id=principal.user.id,
        target_type="invitation",
        target_id=invite_id,
        details={"email": data.email, "role": data.role},
        request=request,
    )
    await db.commit()
    link = f"{settings.public_app_url}/accept-invite?token={token}"
    background.add_task(
        svc.email.send,
        emails.invitation(
            data.email,
            principal.tenant.name,
            principal.tenant.tenant_code,
            principal.user.full_name,
            link,
            settings.invite_ttl_seconds // 3600,
        ),
    )
    return invitation


async def list_pending_invitations(db: AsyncSession) -> list[Invitation]:
    result = await db.scalars(
        select(Invitation)
        .where(
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > utcnow(),
        )
        .order_by(Invitation.created_at.desc())
    )
    return list(result)


async def revoke_invitation(
    db: AsyncSession, principal: Principal, invitation_id: uuid.UUID, *, request: Request
) -> None:
    invitation = await db.get(Invitation, invitation_id)
    if invitation is None or invitation.accepted_at is not None:
        raise not_found("Invitation")
    if invitation.revoked_at is None:
        invitation.revoked_at = utcnow()
        audit.record(
            db,
            tenant_id=principal.tenant_id,
            action="user.invitation_revoked",
            actor_id=principal.user.id,
            target_type="invitation",
            target_id=invitation.id,
            request=request,
        )
    await db.commit()


async def _load_valid_invitation(db: AsyncSession, token: str) -> tuple[Invitation, Tenant]:
    parsed = security.parse_compound_token(token)
    if parsed is None:
        raise INVALID_INVITE
    tenant_id, invite_id = parsed
    await bind_tenant(db, tenant_id)
    invitation = await db.get(Invitation, invite_id)
    if (
        invitation is None
        or invitation.accepted_at is not None
        or invitation.revoked_at is not None
        or invitation.expires_at <= utcnow()
        or not security.token_matches(token, invitation.token_hash)
    ):
        raise INVALID_INVITE
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None or tenant.status != "active":
        raise INVALID_INVITE
    return invitation, tenant


async def preview_invitation(db: AsyncSession, token: str) -> tuple[Invitation, Tenant]:
    # Read-only. Don't roll back here: that would expire the loaded objects before the
    # route reads them. The request-scoped session is closed (and rolled back) afterwards.
    return await _load_valid_invitation(db, token)


async def accept_invitation(
    db: AsyncSession, data: s.InviteAcceptIn, *, request: Request, svc: Services
) -> tuple[User, Tenant, IssuedSession]:
    invitation, tenant = await _load_valid_invitation(db, data.token)
    security.ensure_password_policy(data.password, data.username)
    user = User(
        tenant_id=tenant.id,
        username=data.username,
        email=invitation.email,
        full_name=data.full_name,
        password_hash=await _hash(data.password),
        role=invitation.role,
    )
    await _insert_user(db, user)
    invitation.accepted_at = utcnow()
    user.last_login_at = utcnow()
    issued = _start_session(db, user, request, svc.settings)
    audit.record(
        db,
        tenant_id=tenant.id,
        action="user.joined",
        actor_id=user.id,
        target_type="user",
        target_id=user.id,
        details={"username": user.username, "role": user.role, "via": "invitation"},
        request=request,
    )
    await db.commit()
    return user, tenant, issued


# ---------------------------------------------------------------- user management (admin)


async def list_users(db: AsyncSession) -> list[User]:
    return list(await db.scalars(select(User).order_by(User.created_at)))


async def create_user(
    db: AsyncSession, principal: Principal, data: s.UserCreateIn, *, request: Request
) -> User:
    security.ensure_password_policy(data.temporary_password, data.username)
    user = User(
        tenant_id=principal.tenant_id,
        username=data.username,
        email=data.email,
        full_name=data.full_name,
        password_hash=await _hash(data.temporary_password),
        role=data.role,
        must_change_password=True,
    )
    await _insert_user(db, user)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="user.created",
        actor_id=principal.user.id,
        target_type="user",
        target_id=user.id,
        details={"username": user.username, "role": user.role},
        request=request,
    )
    await db.commit()
    return user


async def update_user(
    db: AsyncSession,
    principal: Principal,
    user_id: uuid.UUID,
    data: s.UserUpdateIn,
    *,
    request: Request,
) -> User:
    target = await db.get(User, user_id)
    if target is None:
        raise not_found("User")

    losing_admin = (
        target.role == ROLE_ADMIN
        and target.status == "active"
        and ((data.role is not None and data.role != ROLE_ADMIN) or data.status == "disabled")
    )
    if data.status == "disabled" and target.id == principal.user.id:
        raise AppError(409, "cannot_disable_self", "You can't disable your own account.")
    if losing_admin and await _active_admins_other_than(db, target.id) == 0:
        raise AppError(409, "last_admin", "A company needs at least one active admin.")

    changes: dict[str, Any] = {}
    if data.full_name is not None and data.full_name != target.full_name:
        target.full_name = data.full_name
        changes["full_name"] = True
    if data.role is not None and data.role != target.role:
        changes["role"] = {"from": target.role, "to": data.role}
        target.role = data.role
    if data.status is not None and data.status != target.status:
        changes["status"] = {"from": target.status, "to": data.status}
        target.status = data.status
        if data.status == "disabled":
            await _revoke_user_sessions(db, target.id)
    if changes:
        audit.record(
            db,
            tenant_id=principal.tenant_id,
            action="user.updated",
            actor_id=principal.user.id,
            target_type="user",
            target_id=target.id,
            details=changes,
            request=request,
        )
    await db.commit()
    return target


async def delete_user(
    db: AsyncSession, principal: Principal, user_id: uuid.UUID, *, request: Request
) -> None:
    target = await db.get(User, user_id)
    if target is None:
        raise not_found("User")
    if target.id == principal.user.id:
        raise AppError(409, "cannot_delete_self", "You can't delete your own account.")
    if (
        target.role == ROLE_ADMIN
        and target.status == "active"
        and await _active_admins_other_than(db, target.id) == 0
    ):
        raise AppError(409, "last_admin", "A company needs at least one active admin.")
    username = target.username
    await db.delete(target)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="user.deleted",
        actor_id=principal.user.id,
        target_type="user",
        target_id=user_id,
        details={"username": username},
        request=request,
    )
    await db.commit()
