"""BigQuery source configuration.

BigQuery has no customer host: traffic only goes to Google's fixed endpoints. The credential
is the one thing that could redirect it (token_uri, external_account / impersonation URLs,
universe_domain), so only plain `service_account` keys pointing at Google are accepted.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ConfigDict, Field, SecretStr, field_validator

from app.connectors.sdk import EngineConfig, EngineSecret

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 (a URL)
ALLOWED_TOKEN_URIS = frozenset({GOOGLE_TOKEN_URI, "https://accounts.google.com/o/oauth2/token"})
GOOGLE_UNIVERSE = "googleapis.com"
BIGQUERY_ENDPOINT = "https://bigquery.googleapis.com"

# Keys Google puts in a downloaded service-account key file. Anything else is refused.
_SA_KEYS = frozenset(
    {
        "type",
        "project_id",
        "private_key_id",
        "private_key",
        "client_email",
        "client_id",
        "auth_uri",
        "token_uri",
        "auth_provider_x509_cert_url",
        "client_x509_cert_url",
        "universe_domain",
    }
)
_URL_KEYS_PREFIXES = {
    "auth_uri": ("https://accounts.google.com/",),
    "auth_provider_x509_cert_url": ("https://www.googleapis.com/",),
    "client_x509_cert_url": ("https://www.googleapis.com/",),
}

PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
LOCATION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,39}$")


def parse_service_account(text: str) -> dict[str, Any]:
    """Validate a service-account key file. Error messages never include key material."""
    try:
        info = json.loads(text)
    except ValueError:
        raise ValueError("the service account key must be the JSON key file") from None
    if not isinstance(info, dict):
        raise ValueError("the service account key must be a JSON object")
    if info.get("type") != "service_account":
        raise ValueError(
            'only service account keys ("type": "service_account") are supported; '
            "external account / workload identity / user credentials are not"
        )
    unknown = sorted(set(info) - _SA_KEYS)
    if unknown:
        raise ValueError(f"unexpected fields in the key file: {', '.join(unknown[:5])}")
    for key in ("private_key", "client_email"):
        if not isinstance(info.get(key), str) or not info[key]:
            raise ValueError(f"the key file is missing {key}")
    if not re.match(r"^[^@\s]+@[A-Za-z0-9.-]+$", info["client_email"]):
        raise ValueError("the key file has an invalid client_email")
    if "-----BEGIN PRIVATE KEY-----" not in info["private_key"]:
        raise ValueError("the key file's private_key isn't a PEM private key")
    token_uri = info.get("token_uri", GOOGLE_TOKEN_URI)
    if token_uri not in ALLOWED_TOKEN_URIS:
        raise ValueError("the key file's token_uri must be Google's (oauth2.googleapis.com)")
    if info.get("universe_domain", GOOGLE_UNIVERSE) != GOOGLE_UNIVERSE:
        raise ValueError("only the googleapis.com universe is supported")
    for key, prefixes in _URL_KEYS_PREFIXES.items():
        value = info.get(key)
        if value is not None and (not isinstance(value, str) or not value.startswith(prefixes)):
            raise ValueError(f"the key file's {key} must point at Google")
    for key in ("project_id", "private_key_id", "client_id"):
        if key in info and not isinstance(info[key], str):
            raise ValueError(f"the key file's {key} must be a string")
    return info


class BigQueryConfig(EngineConfig):
    project_id: str = Field(
        min_length=6,
        max_length=30,
        title="Project ID",
        description="The Google Cloud project that runs (and pays for) the queries.",
        json_schema_extra={"ui": {"group": "connection", "placeholder": "acme-analytics"}},
    )
    location: str = Field(
        "US",
        max_length=40,
        title="Location",
        description="Where your datasets live, e.g. US, EU or us-east1.",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    default_dataset: str | None = Field(
        None,
        max_length=1024,
        title="Default dataset",
        description="Used for table names written without a dataset.",
        json_schema_extra={"ui": {"group": "connection"}},
    )
    datasets: list[str] = Field(
        default_factory=list,
        max_length=50,
        title="Datasets",
        description="Only discover these datasets (leave empty for all).",
        json_schema_extra={"ui": {"group": "advanced", "widget": "tags"}},
    )
    maximum_gb_billed: float = Field(
        10.0,
        gt=0,
        le=10_000,
        title="Max data scanned per query (GB)",
        description="Queries that would scan more are refused before they run (dry-run check) "
        "and capped by BigQuery.",
        json_schema_extra={"ui": {"group": "advanced"}},
    )
    use_query_cache: bool = Field(
        True,
        title="Use cached results",
        description="Cached results are free and fast.",
        json_schema_extra={"ui": {"group": "advanced"}},
    )

    @property
    def maximum_bytes_billed(self) -> int:
        return int(self.maximum_gb_billed * 1024**3)

    @field_validator("project_id")
    @classmethod
    def _project(cls, value: str) -> str:
        v = value.strip()
        if not PROJECT_RE.match(v):
            raise ValueError("enter the project ID (lowercase letters, digits and hyphens)")
        return v

    @field_validator("location")
    @classmethod
    def _location(cls, value: str) -> str:
        v = value.strip()
        if not LOCATION_RE.match(v):
            raise ValueError("enter a BigQuery location such as US, EU or us-east1")
        return v

    @field_validator("default_dataset")
    @classmethod
    def _dataset(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        if not DATASET_RE.match(value.strip()):
            raise ValueError("dataset names use letters, digits and underscores only")
        return value.strip()

    @field_validator("datasets")
    @classmethod
    def _datasets(cls, value: list[str]) -> list[str]:
        for item in value:
            if not DATASET_RE.match(item):
                raise ValueError("dataset names use letters, digits and underscores only")
        return value


class BigQuerySecret(EngineSecret):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    service_account_json: SecretStr = Field(
        min_length=2,
        max_length=16_384,
        title="Service account key (JSON)",
        description="The JSON key file of a service account with BigQuery Data Viewer and "
        "BigQuery Job User.",
        json_schema_extra={"ui": {"group": "credentials", "widget": "code"}},
    )

    @field_validator("service_account_json")
    @classmethod
    def _key(cls, value: SecretStr) -> SecretStr:
        parse_service_account(value.get_secret_value())
        return value

    def info(self) -> dict[str, Any]:
        return parse_service_account(self.service_account_json.get_secret_value())
