from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.connectors.catalog import CatalogEntry
from app.connectors.sdk import TestReport

SourceStatus = Literal["draft", "connected", "error", "disabled"]


class CatalogOut(BaseModel):
    egress_ips: list[str]
    entries: list[CatalogEntry]


class SourceCreateIn(BaseModel):
    preset_id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    profile: str | None = Field(default=None, max_length=32)
    config: dict[str, Any]
    secret: dict[str, Any]


class SourceUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] | None = None  # merged over the current config


class SecretUpdateIn(BaseModel):
    secret: dict[str, Any]


class SourceSummaryOut(BaseModel):
    """What members see (source picker)."""

    id: uuid.UUID
    name: str
    description: str | None
    preset_id: str
    engine: str
    status: SourceStatus


class SourceOut(SourceSummaryOut):
    profile: str | None
    config: dict[str, Any]
    secret_fields: list[str]  # names only; values are never returned
    access_scope: Literal["all", "users"]
    last_tested_at: datetime | None
    last_test: TestReport | None
    last_error: str | None
    schema_synced_at: datetime | None
    exposed_count: int
    created_at: datetime
    updated_at: datetime


class TestResultOut(BaseModel):
    source: SourceOut
    report: TestReport


class ColumnOut(BaseModel):
    name: str
    type: str
    nullable: bool
    hidden: bool
    description: str | None
    pii_suspect: bool


class SchemaObjectOut(BaseModel):
    path: str
    kind: str
    name: str
    namespace: str | None
    row_estimate: int | None
    exposed: bool
    description: str | None  # the admin's description
    synonyms: list[str]
    columns: list[ColumnOut]
    # What the system itself says about the object (API operation summary, MCP tool
    # description). Untrusted for MCP: show verbatim as text, never as HTML.
    source_description: str | None = None
    # Engine details shown to the admin before enabling: HTTP method/path, input schema,
    # MCP annotations (readOnlyHint ...).
    details: dict[str, Any] = Field(default_factory=dict)
    # The admin must tick "this does not modify data" to expose it.
    requires_confirmation: bool = False
    confirmed: bool = False
    # Exposed, but the object changed since the admin enabled/confirmed it; it is NOT
    # offered to the AI until the admin reviews and saves again.
    needs_review: bool = False
    # Send back with the exposure so the server can refuse a save made against a stale view.
    fingerprint: str = ""


class SchemaOut(BaseModel):
    synced_at: datetime | None
    version: int | None
    truncated: bool
    diff: dict[str, Any]
    stale_exposures: list[str]  # exposed paths that no longer exist in the source
    objects: list[SchemaObjectOut]


class ColumnSettingIn(BaseModel):
    name: str = Field(max_length=256)
    hidden: bool = False
    description: str | None = Field(default=None, max_length=1000)


class ExposureItemIn(BaseModel):
    path: str = Field(max_length=512)
    description: str | None = Field(default=None, max_length=2000)
    synonyms: list[str] = Field(default_factory=list, max_length=20)
    columns: list[ColumnSettingIn] = Field(default_factory=list, max_length=2000)
    # Required (true) for objects with requires_confirmation, unless already confirmed for
    # the current definition.
    confirm: bool = False
    # The fingerprint the admin saw. If given and the object changed since, the save is refused.
    fingerprint: str | None = Field(default=None, max_length=64)


class ExposureIn(BaseModel):
    """Replace semantics: objects not listed are no longer exposed."""

    objects: list[ExposureItemIn] = Field(max_length=2000)


class AccessIn(BaseModel):
    scope: Literal["all", "users"]
    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)


class AccessOut(BaseModel):
    scope: Literal["all", "users"]
    user_ids: list[uuid.UUID]
