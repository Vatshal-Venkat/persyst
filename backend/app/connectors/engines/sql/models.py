from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, SecretStr, field_validator

from app.connectors.sdk import EngineConfig, EngineSecret

_IDENT = re.compile(r"^[A-Za-z0-9_$\-]{1,128}$")


class SqlConfig(EngineConfig):
    host: str = Field(
        min_length=1,
        max_length=253,
        title="Host",
        description="Public hostname or IP of the database server.",
        json_schema_extra={"ui": {"group": "connection", "placeholder": "db.example.com"}},
    )
    port: int = Field(
        5432, ge=1, le=65535, title="Port", json_schema_extra={"ui": {"group": "connection"}}
    )
    database: str = Field(
        min_length=1,
        max_length=128,
        title="Database",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    username: str = Field(
        min_length=1,
        max_length=128,
        title="Username",
        description="Use a read-only user.",
        json_schema_extra={"ui": {"group": "credentials"}},
    )
    sslmode: Literal["disable", "require", "verify-full"] = Field(
        "require",
        title="SSL mode",
        description="'verify-full' also checks the server certificate and hostname.",
        json_schema_extra={"ui": {"group": "advanced", "widget": "select"}},
    )
    schemas: list[str] = Field(
        default_factory=list,
        max_length=50,
        title="Schemas",
        description="Only discover these schemas (leave empty for all).",
        json_schema_extra={"ui": {"group": "advanced", "widget": "tags"}},
    )

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        v = value.strip()
        if "://" in v or "/" in v or " " in v or "@" in v:
            raise ValueError("enter just the hostname or IP, without protocol, path or user")
        return v

    @field_validator("schemas")
    @classmethod
    def _schemas(cls, value: list[str]) -> list[str]:
        for item in value:
            if not _IDENT.match(item):
                raise ValueError(f"invalid schema name: {item!r}")
        return value


class SqlSecret(EngineSecret):
    password: SecretStr = Field(
        min_length=1,
        max_length=1024,
        title="Password",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
