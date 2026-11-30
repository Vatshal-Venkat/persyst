"""Password hashing, opaque tokens and JWT access tokens."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.errors import AppError

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("persyst-dummy-password-for-constant-time")

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "persyst"

# ---------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify(password: str) -> None:
    """Spend the same time as a real verification so unknown accounts aren't detectable."""
    verify_password(_DUMMY_HASH, password)


def password_needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


def password_problems(password: str, username: str | None = None) -> list[str]:
    problems: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        problems.append(f"Use at most {MAX_PASSWORD_LENGTH} characters.")
    if username and username.lower() in password.lower():
        problems.append("Don't include your username in your password.")
    if password.strip() and len(set(password)) < 4:
        problems.append("Use a less repetitive password.")
    return problems


def ensure_password_policy(password: str, username: str | None = None) -> None:
    problems = password_problems(password, username)
    if problems:
        raise AppError(
            422,
            "weak_password",
            " ".join(problems),
            fields=[{"loc": ["body", "password"], "message": p} for p in problems],
        )


# ---------------------------------------------------------------- opaque tokens
# Compound tokens look like "<tenant uuid hex>.<row uuid hex>.<secret>". The tenant part lets
# pre-auth flows (refresh, invite, reset) set the tenant context and then find the row under
# normal row-level security. Only a SHA-256 of the whole token is stored.


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make_compound_token(tenant_id: uuid.UUID, row_id: uuid.UUID) -> tuple[str, str]:
    token = f"{tenant_id.hex}.{row_id.hex}.{secrets.token_urlsafe(32)}"
    return token, hash_token(token)


def parse_compound_token(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    parts = token.split(".")
    if len(parts) != 3 or not parts[2] or len(token) > 200:
        return None
    try:
        return uuid.UUID(hex=parts[0]), uuid.UUID(hex=parts[1])
    except ValueError:
        return None


def token_matches(token: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), stored_hash)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(24)


# ---------------------------------------------------------------- access tokens (JWT)


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    session_id: uuid.UUID
    role: str


def create_access_token(
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    session_id: uuid.UUID,
    role: str,
    settings: Settings,
) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "tid": str(tenant_id),
        "sid": str(session_id),
        "role": role,
        "typ": "access",
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + settings.access_token_ttl_seconds,
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, settings: Settings) -> AccessClaims:
    invalid = AppError(401, "invalid_token", "Your session has expired. Please sign in again.")
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.PyJWTError:
        raise invalid from None
    if payload.get("typ") != "access":
        raise invalid
    try:
        return AccessClaims(
            user_id=uuid.UUID(payload["sub"]),
            tenant_id=uuid.UUID(payload["tid"]),
            session_id=uuid.UUID(payload["sid"]),
            role=str(payload["role"]),
        )
    except (KeyError, ValueError):
        raise invalid from None


# ---------------------------------------------------------------- platform admin tokens
# Separate token type ("platform") so a tenant access token can never act as a platform token.


def create_platform_token(admin_id: uuid.UUID, settings: Settings) -> str:
    now = int(time.time())
    payload = {
        "sub": str(admin_id),
        "typ": "platform",
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + settings.platform_token_ttl_seconds,
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_platform_token(token: str, settings: Settings) -> uuid.UUID:
    invalid = AppError(401, "invalid_token", "Please sign in to the platform console again.")
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.PyJWTError:
        raise invalid from None
    if payload.get("typ") != "platform":
        raise invalid
    try:
        return uuid.UUID(payload["sub"])
    except (KeyError, ValueError):
        raise invalid from None
