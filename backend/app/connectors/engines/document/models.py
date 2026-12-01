"""Config and secret for MongoDB sources.

There is deliberately no "connection string" field: the client is built from these validated
parts, so a user can't smuggle options (or other hosts) in through a URI.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator

from app.connectors.guards.network import BlockedTarget, parse_host
from app.connectors.sdk import EngineConfig, EngineSecret

# MongoDB database names can't contain /\. "$*<>:|? or spaces.
_DB_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,63}$")

# mongodb+srv lets DNS (and then the cluster itself) choose which servers we connect to, so
# it is limited to MongoDB Atlas until connections can be pinned per member.
ATLAS_SUFFIX = ".mongodb.net"
SRV_ATLAS_ONLY = (
    "mongodb+srv is only supported for MongoDB Atlas clusters (*.mongodb.net). "
    "For other servers use 'mongodb' with a host and port."
)


def is_atlas_host(host: str) -> bool:
    name = host.strip().rstrip(".").lower()
    return name.endswith(ATLAS_SUFFIX) and name.count(".") >= 2


class MongoConfig(EngineConfig):
    host: str = Field(
        min_length=1,
        max_length=253,
        title="Host",
        description=(
            "Public hostname or IP of the server. For MongoDB Atlas, choose 'mongodb+srv' and "
            "enter the cluster address, e.g. cluster0.abcde.mongodb.net."
        ),
        json_schema_extra={
            "ui": {"group": "connection", "placeholder": "cluster0.abcde.mongodb.net"}
        },
    )
    port: int = Field(
        27017,
        ge=1,
        le=65535,
        title="Port",
        description="Ignored for mongodb+srv.",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    scheme: Literal["mongodb", "mongodb+srv"] = Field(
        "mongodb",
        title="Connection type",
        description="'mongodb+srv' looks up the cluster's servers via DNS (MongoDB Atlas).",
        json_schema_extra={"ui": {"group": "connection", "widget": "select"}},
    )
    database: str = Field(
        min_length=1,
        max_length=63,
        title="Database",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    username: str = Field(
        min_length=1,
        max_length=128,
        title="Username",
        description="Use a user with only the 'read' role.",
        json_schema_extra={"ui": {"group": "credentials"}},
    )
    auth_source: str = Field(
        "admin",
        min_length=1,
        max_length=63,
        title="Authentication database",
        description="Where the user is defined (usually 'admin').",
        json_schema_extra={"ui": {"group": "advanced"}},
    )
    tls: Literal["require", "disable"] = Field(
        "require",
        title="TLS",
        description="'require' encrypts the connection and verifies the server certificate.",
        json_schema_extra={"ui": {"group": "advanced", "widget": "select"}},
    )

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        v = value.strip()
        if "://" in v or "/" in v or " " in v or "@" in v or "," in v or "?" in v:
            raise ValueError("enter just the hostname or IP, without protocol, path or user")
        try:
            parse_host(v)
        except BlockedTarget as exc:
            raise ValueError(str(exc)) from None
        return v

    @field_validator("database", "auth_source")
    @classmethod
    def _db_name(cls, value: str) -> str:
        if not _DB_NAME.match(value):
            raise ValueError("use letters, digits, '_' or '-' only")
        return value

    @model_validator(mode="after")
    def _srv_only_for_atlas(self) -> MongoConfig:
        if self.srv and not is_atlas_host(self.host):
            raise ValueError(SRV_ATLAS_ONLY)
        return self

    @property
    def srv(self) -> bool:
        return self.scheme == "mongodb+srv"


class MongoSecret(EngineSecret):
    password: SecretStr = Field(
        min_length=1,
        max_length=1024,
        title="Password",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
