from __future__ import annotations

import re
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator

from app.connectors.sdk import EngineConfig, EngineSecret

HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# Headers an admin may not set: transport-level ones the HTTP client owns.
RESERVED_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "accept",
        "accept-encoding",
        "cookie",
        "user-agent",
        "mcp-session-id",
        "mcp-protocol-version",
        "last-event-id",
    }
)


def check_header_name(name: str) -> str:
    if not HEADER_NAME.match(name):
        raise ValueError("use letters, digits and '-' only (e.g. X-API-Key)")
    if name.lower() in RESERVED_HEADERS:
        raise ValueError(f"{name} can't be used as an auth header")
    return name


class McpConfig(EngineConfig):
    url: str = Field(
        min_length=8,
        max_length=2048,
        title="Server URL",
        description="The MCP server's Streamable HTTP endpoint (https). stdio servers aren't "
        "supported; expose them over HTTP first.",
        json_schema_extra={
            "ui": {"group": "connection", "placeholder": "https://mcp.example.com/mcp"}
        },
    )
    auth_type: Literal["none", "bearer", "header"] = Field(
        "bearer",
        title="Authentication",
        description="Bearer token (Authorization header), a custom header, or none.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "select"}},
    )
    header_name: str | None = Field(
        None,
        max_length=64,
        title="Header name",
        description="Only for custom header auth, e.g. X-API-Key.",
        json_schema_extra={"ui": {"group": "credentials", "placeholder": "X-API-Key"}},
    )

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        v = value.strip()
        parts = urlsplit(v)
        # Scheme is re-checked against settings (https only outside dev) at connect time.
        if parts.scheme.lower() not in ("https", "http"):
            raise ValueError("enter an https:// URL (stdio and other transports aren't supported)")
        if not parts.hostname:
            raise ValueError("the URL needs a host name")
        if "@" in parts.netloc:
            raise ValueError("don't put credentials in the URL; use the token field")
        if parts.fragment:
            raise ValueError("the URL can't contain a '#' fragment")
        if any(c.isspace() for c in v):
            raise ValueError("the URL can't contain spaces")
        return v

    @field_validator("header_name")
    @classmethod
    def _header_name(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return check_header_name(value.strip())

    @model_validator(mode="after")
    def _auth(self) -> Self:
        if self.auth_type == "header" and not self.header_name:
            raise ValueError("header auth needs a header name")
        return self


class McpSecret(EngineSecret):
    token: SecretStr | None = Field(
        None,
        max_length=8192,
        title="Token",
        description="Sent as 'Authorization: Bearer <token>' or in your custom header. "
        "Leave empty when the server needs no authentication.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )

    @field_validator("token")
    @classmethod
    def _token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if not raw.strip():
            return None
        if any(c in raw for c in "\r\n\x00"):
            raise ValueError("the token contains invalid characters")
        return SecretStr(raw.strip())
