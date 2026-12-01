"""Snowflake source configuration.

The server host is never typed by the admin: it is derived from a strictly validated account
identifier, so it is always `<account>.snowflakecomputing.com` (SSRF invariant 5).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import ConfigDict, Field, SecretStr, field_validator

from app.connectors.sdk import EngineConfig, EngineSecret

# orgname-accountname (preferred) or a legacy locator, optionally with region and cloud:
# "acme-analytics", "xy12345", "xy12345.us-east-2", "xy12345.us-east-2.aws".
ACCOUNT_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?(?:\.[a-z0-9][a-z0-9-]{0,30}){0,2}$"
)
# Unquoted Snowflake identifiers only (they are embedded in SHOW GRANTS TO ROLE ...).
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,254}$")
SNOWFLAKE_DOMAIN = "snowflakecomputing.com"
_FORBIDDEN_LABELS = {"privatelink", "snowflakecomputing", "com", "cn", "global"}


def snowflake_host(account: str) -> str:
    # Hostnames can't carry underscores; Snowflake maps them to hyphens.
    return f"{account.replace('_', '-')}.{SNOWFLAKE_DOMAIN}"


def _ident(value: str, what: str) -> str:
    v = value.strip()
    if not IDENT_RE.match(v):
        raise ValueError(f"enter a plain {what} name (letters, digits, _ and $)")
    return v.upper()


class SnowflakeConfig(EngineConfig):
    account: str = Field(
        min_length=1,
        max_length=120,
        title="Account identifier",
        description="Like 'myorg-myaccount' (or a legacy locator such as 'xy12345.us-east-2.aws'). "
        "Not the full URL.",
        json_schema_extra={"ui": {"group": "connection", "placeholder": "myorg-myaccount"}},
    )
    warehouse: str = Field(
        min_length=1,
        max_length=255,
        title="Warehouse",
        description="A small warehouse dedicated to Persyst keeps cost predictable.",
        json_schema_extra={"ui": {"group": "connection", "placeholder": "PERSYST_WH"}},
    )
    database: str = Field(
        min_length=1,
        max_length=255,
        title="Database",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    schema_name: str = Field(
        "PUBLIC",
        min_length=1,
        max_length=255,
        title="Default schema",
        description="Used for table names written without a schema.",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    role: str | None = Field(
        None,
        max_length=255,
        title="Role",
        description="Use a read-only role (see setup help). Empty = the user's default role.",
        json_schema_extra={"ui": {"group": "credentials", "placeholder": "PERSYST_READER"}},
    )
    username: str = Field(
        min_length=1,
        max_length=255,
        title="Username",
        json_schema_extra={"ui": {"group": "credentials"}},
    )
    auth_method: Literal["key_pair", "password"] = Field(
        "key_pair",
        title="Sign in with",
        description="Key-pair authentication is recommended (Snowflake is phasing out passwords "
        "for service users).",
        json_schema_extra={"ui": {"group": "credentials", "widget": "select"}},
    )
    schemas: list[str] = Field(
        default_factory=list,
        max_length=50,
        title="Schemas",
        description="Only discover these schemas (leave empty for all).",
        json_schema_extra={"ui": {"group": "advanced", "widget": "tags"}},
    )

    @field_validator("account")
    @classmethod
    def _account(cls, value: str) -> str:
        v = value.strip().lower()
        if not ACCOUNT_RE.match(v) or set(v.split(".")) & _FORBIDDEN_LABELS:
            raise ValueError(
                "enter only the account identifier, e.g. 'myorg-myaccount' "
                "(no https://, no .snowflakecomputing.com, no privatelink)"
            )
        return v

    @field_validator("warehouse", "database", "schema_name")
    @classmethod
    def _names(cls, value: str) -> str:
        return _ident(value, "object")

    @field_validator("role")
    @classmethod
    def _role(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _ident(value, "role")

    @field_validator("schemas")
    @classmethod
    def _schemas(cls, value: list[str]) -> list[str]:
        return [_ident(item, "schema") for item in value]


class SnowflakeSecret(EngineSecret):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    password: SecretStr | None = Field(
        None,
        max_length=1024,
        title="Password",
        description="Only for password sign-in.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )
    private_key: SecretStr | None = Field(
        None,
        max_length=16_384,
        title="Private key (PKCS#8 PEM)",
        description="Contents of rsa_key.p8, including the BEGIN/END lines.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "code"}},
    )
    private_key_passphrase: SecretStr | None = Field(
        None,
        max_length=1024,
        title="Private key passphrase",
        description="Only if the key is encrypted.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "password"}},
    )

    @field_validator("private_key")
    @classmethod
    def _pem(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        text = value.get_secret_value().strip()
        if not text:
            return None
        if not re.match(r"^-----BEGIN (ENCRYPTED )?PRIVATE KEY-----", text):
            raise ValueError(
                "paste a PKCS#8 PEM key (starts with -----BEGIN PRIVATE KEY----- or "
                "-----BEGIN ENCRYPTED PRIVATE KEY-----)"
            )
        return SecretStr(text)
