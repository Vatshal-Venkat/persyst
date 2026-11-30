from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.tenancy.codes import format_tenant_code

Role = Literal["admin", "member"]
UserStatus = Literal["active", "disabled"]

_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def _username(value: str) -> str:
    v = value.strip().lower()
    if not _USERNAME.match(v):
        raise ValueError(
            "3 to 32 characters: letters, numbers, '.', '_' or '-', "
            "starting with a letter or number"
        )
    return v


def _lower_email(value: str) -> str:
    return value.strip().lower()


def _clean_text(value: str) -> str:
    v = " ".join(value.split())
    if not v:
        raise ValueError("must not be empty")
    return v


Username = Annotated[str, AfterValidator(_username)]
Email = Annotated[EmailStr, AfterValidator(_lower_email)]
Name = Annotated[str, Field(max_length=200), AfterValidator(_clean_text)]
Password = Annotated[str, Field(min_length=1, max_length=256)]


# ---------------------------------------------------------------- outputs


class TenantOut(BaseModel):
    name: str
    tenant_id: str  # formatted XXXX-XXXX

    @classmethod
    def of(cls, name: str, code: str) -> TenantOut:
        return cls(name=name, tenant_id=format_tenant_code(code))


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str
    full_name: str
    role: Role
    status: UserStatus
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime


class SessionOut(BaseModel):
    user: UserOut
    tenant: TenantOut
    csrf_token: str


class MeOut(BaseModel):
    user: UserOut
    tenant: TenantOut


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: Role
    expires_at: datetime
    created_at: datetime


class InvitePreviewOut(BaseModel):
    tenant: TenantOut
    email: str
    role: Role
    expires_at: datetime


class AcceptedOut(BaseModel):
    detail: str


# ---------------------------------------------------------------- inputs


class RegisterIn(BaseModel):
    company_name: Name
    full_name: Name
    email: Email
    username: Username
    password: Password
    invite_code: str | None = Field(default=None, max_length=100)


class LoginIn(BaseModel):
    tenant_id: str = Field(max_length=32)
    username: str = Field(max_length=64)
    password: Password


class PasswordChangeIn(BaseModel):
    current_password: Password
    new_password: Password


class ForgotPasswordIn(BaseModel):
    tenant_id: str = Field(max_length=32)
    username_or_email: str = Field(max_length=320)


class ResetPasswordIn(BaseModel):
    token: str = Field(max_length=200)
    new_password: Password


class ForgotTenantIdIn(BaseModel):
    email: Email


class InviteCreateIn(BaseModel):
    email: Email
    role: Role = "member"


class InviteAcceptIn(BaseModel):
    token: str = Field(max_length=200)
    username: Username
    full_name: Name
    password: Password


class UserCreateIn(BaseModel):
    username: Username
    email: Email
    full_name: Name
    role: Role = "member"
    temporary_password: Password


class UserUpdateIn(BaseModel):
    full_name: Name | None = None
    role: Role | None = None
    status: UserStatus | None = None


class MeUpdateIn(BaseModel):
    full_name: Name


class TenantUpdateIn(BaseModel):
    name: Name
