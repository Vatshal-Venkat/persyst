"""Config and secret models for the REST engine (rendered as forms from JSON Schema)."""

from __future__ import annotations

import re
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.connectors.sdk import EngineConfig, EngineSecret

AuthType = Literal["none", "bearer", "basic", "api_key_header", "api_key_query"]

ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-\[\]]{0,63}$")

# Headers a source may never set itself: transport-level, identity and auth (auth comes only
# from the encrypted secret).
FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "te",
        "upgrade",
        "trailer",
        "keep-alive",
        "expect",
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "user-agent",
        "forwarded",
    }
)
MAX_SPEC_CHARS = 1_000_000


def check_header_name(name: str, *, allow_authorization: bool = False) -> str:
    if not _HEADER_NAME.match(name):
        raise ValueError(f"invalid header name: {name!r}")
    lowered = name.lower()
    if allow_authorization and lowered == "authorization":
        return name
    if (
        lowered in FORBIDDEN_HEADERS
        or lowered.startswith(("proxy-", "x-forwarded-", "sec-"))
        or lowered == "x-real-ip"
    ):
        raise ValueError(f"the {name} header can't be set here")
    return name


def normalize_base_url(value: str) -> str:
    v = value.strip()
    try:
        url = httpx.URL(v)
    except (httpx.InvalidURL, TypeError):
        raise ValueError("enter a full URL like https://api.example.com") from None
    if url.scheme not in ("https", "http") or not url.host:
        raise ValueError("enter a full URL like https://api.example.com")
    if url.userinfo:
        raise ValueError("don't put credentials in the URL; use the credential fields")
    if url.query or url.fragment or "?" in v or "#" in v:
        raise ValueError("the base URL can't contain a query string or fragment")
    return v.rstrip("/")


class EndpointParam(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(title="Name", max_length=64)
    location: Literal["path", "query"] = Field("query", title="In")
    type: Literal["string", "integer", "number", "boolean"] = Field("string", title="Type")
    required: bool = Field(False, title="Required")
    description: str | None = Field(None, max_length=500, title="Description")
    enum: list[str] | None = Field(None, max_length=50, title="Allowed values")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not _PARAM_NAME.match(value):
            raise ValueError(f"invalid parameter name: {value!r}")
        return value


class Endpoint(BaseModel):
    """One manually defined API operation (Custom REST)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        title="Tool name",
        description="Lowercase, e.g. list_orders.",
        json_schema_extra={"ui": {"placeholder": "list_orders"}},
    )
    method: Literal["GET", "POST"] = Field(
        "GET",
        title="Method",
        description="POST only for read-only operations such as search; needs confirmation.",
        json_schema_extra={"ui": {"widget": "select"}},
    )
    path: str = Field(
        title="Path",
        max_length=500,
        json_schema_extra={"ui": {"placeholder": "/v1/orders/{order_id}"}},
    )
    description: str = Field("", max_length=1000, title="What it returns")
    params: list[EndpointParam] = Field(default_factory=list, max_length=30, title="Parameters")
    items_path: str | None = Field(
        None,
        max_length=200,
        title="Result list path",
        description="Where the list of records is in the JSON response, e.g. data.items.",
    )

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not ACTION_RE.match(value):
            raise ValueError("use lowercase letters, digits and _ (max 32), starting with a letter")
        return value


class RestConfig(EngineConfig):
    base_url: str = Field(
        min_length=8,
        max_length=500,
        title="Base URL",
        description="Every call goes to this address. Must be https.",
        json_schema_extra={"ui": {"group": "connection", "placeholder": "https://api.example.com"}},
    )
    auth_type: AuthType = Field(
        "bearer",
        title="Authentication",
        json_schema_extra={"ui": {"group": "credentials", "widget": "select"}},
    )
    api_key_name: str | None = Field(
        None,
        max_length=64,
        title="API key header / parameter name",
        description="For API key authentication, e.g. X-API-Key or api_key.",
        json_schema_extra={"ui": {"group": "credentials", "placeholder": "X-API-Key"}},
    )
    headers: dict[str, str] = Field(
        default_factory=dict,
        title="Extra headers",
        description="Static, non-secret headers sent with every request.",
        json_schema_extra={"ui": {"group": "advanced", "widget": "keyvalue"}},
    )
    test_path: str | None = Field(
        None,
        max_length=300,
        title="Test path",
        description="A cheap GET endpoint used to check the credentials, e.g. /me.",
        json_schema_extra={"ui": {"group": "advanced", "placeholder": "/v1/me"}},
    )
    openapi_url: str | None = Field(
        None,
        max_length=500,
        title="OpenAPI spec URL",
        description="OpenAPI 3.x document (JSON or YAML) to import operations from.",
        json_schema_extra={"ui": {"group": "operations", "placeholder": "https://…/openapi.json"}},
    )
    openapi_spec: str | None = Field(
        None,
        max_length=MAX_SPEC_CHARS,
        title="OpenAPI spec (paste)",
        description="Or paste the OpenAPI 3.x document here.",
        json_schema_extra={"ui": {"group": "operations", "widget": "code"}},
    )
    endpoints: list[Endpoint] = Field(
        default_factory=list,
        max_length=100,
        title="Endpoints",
        description="Or define operations by hand.",
        json_schema_extra={"ui": {"group": "operations", "widget": "endpoints"}},
    )

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @field_validator("openapi_url")
    @classmethod
    def _openapi_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            url = httpx.URL(value.strip())
        except (httpx.InvalidURL, TypeError):
            raise ValueError("enter a full https:// URL") from None
        if url.scheme not in ("https", "http") or not url.host or url.userinfo:
            raise ValueError("enter a full https:// URL without credentials")
        return value.strip()

    @field_validator("headers")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 20:
            raise ValueError("at most 20 extra headers")
        for name, header_value in value.items():
            check_header_name(name)
            if len(header_value) > 1000 or any(c in header_value for c in "\r\n\0"):
                raise ValueError(f"invalid value for header {name}")
        return value

    @field_validator("test_path")
    @classmethod
    def _test_path(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        v = value.strip()
        if not v.startswith("/") or "://" in v or "#" in v or ".." in v:
            raise ValueError("enter a path starting with /, e.g. /v1/me")
        return v

    @model_validator(mode="after")
    def _auth(self) -> RestConfig:
        if self.auth_type in ("api_key_header", "api_key_query"):
            if not self.api_key_name:
                raise ValueError("API key authentication needs the header/parameter name")
            if self.auth_type == "api_key_header":
                check_header_name(self.api_key_name, allow_authorization=True)
            elif not _PARAM_NAME.match(self.api_key_name):
                raise ValueError("invalid API key parameter name")
        names = [e.name for e in self.endpoints]
        if len(names) != len(set(names)):
            raise ValueError("endpoint names must be unique")
        return self


class RestSecret(EngineSecret):
    token: SecretStr | None = Field(
        None,
        max_length=4096,
        title="Bearer token",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
    username: SecretStr | None = Field(
        None,
        max_length=256,
        title="Username",
        json_schema_extra={"ui": {"group": "credentials"}},
    )
    password: SecretStr | None = Field(
        None,
        max_length=4096,
        title="Password",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
    api_key: SecretStr | None = Field(
        None,
        max_length=4096,
        title="API key",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
