"""Connector SDK: the contract every engine implements, plus shared types.

An *engine* is code for a family of systems (SQL, REST, MCP, ...). A *preset* is a YAML
catalog entry that specializes an engine (PostgreSQL, Supabase, Jira, ...). A *source* is
one configured connection in a tenant.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.core.config import Settings

# ---------------------------------------------------------------- test reports


class StageStatus(StrEnum):
    PASSED = "passed"
    WARNING = "warning"
    FAILED = "failed"
    SKIPPED = "skipped"


class TestStage(BaseModel):
    key: str
    label: str
    status: StageStatus
    detail: str | None = None


class TestReport(BaseModel):
    stages: list[TestStage]

    @property
    def ok(self) -> bool:
        return all(s.status != StageStatus.FAILED for s in self.stages)

    @property
    def first_failure(self) -> TestStage | None:
        return next((s for s in self.stages if s.status == StageStatus.FAILED), None)


class StageRecorder:
    """Builds a report from a fixed list of stages; unfinished stages become 'skipped'."""

    def __init__(self, stages: list[tuple[str, str]]) -> None:
        self._order = stages
        self._results: dict[str, TestStage] = {}

    def set(self, key: str, status: StageStatus, detail: str | None = None) -> None:
        label = dict(self._order)[key]
        self._results[key] = TestStage(key=key, label=label, status=status, detail=detail)

    def passed(self, key: str, detail: str | None = None) -> None:
        self.set(key, StageStatus.PASSED, detail)

    def warn(self, key: str, detail: str) -> None:
        self.set(key, StageStatus.WARNING, detail)

    def fail(self, key: str, detail: str) -> None:
        self.set(key, StageStatus.FAILED, detail)

    def report(self) -> TestReport:
        return TestReport(
            stages=[
                self._results.get(k) or TestStage(key=k, label=lbl, status=StageStatus.SKIPPED)
                for k, lbl in self._order
            ]
        )


# ---------------------------------------------------------------- discovery


class ColumnInfo(BaseModel):
    name: str
    type: str
    nullable: bool = True


class ObjectInfo(BaseModel):
    """A queryable object: table/view (SQL), collection, project, API operation, MCP tool."""

    path: str  # stable identifier, e.g. "public.orders"
    kind: Literal["table", "view", "collection", "project", "operation", "tool"]
    name: str
    namespace: str | None = None
    columns: list[ColumnInfo] = Field(default_factory=list)
    row_estimate: int | None = None
    description: str | None = None


class SchemaSnapshot(BaseModel):
    objects: list[ObjectInfo]
    truncated: bool = False  # discovery hit the object limit

    def by_path(self) -> dict[str, ObjectInfo]:
        return {o.path: o for o in self.objects}


# ---------------------------------------------------------------- engine contract


@dataclass(frozen=True)
class SourceContext:
    tenant_id: uuid.UUID
    source_id: uuid.UUID
    config: BaseModel
    secret: BaseModel
    settings: Settings
    profile: str | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def secret_values(self) -> list[str]:
        """Plaintext secret values, for scrubbing from error messages."""
        out: list[str] = []
        for value in self.secret.model_dump().values():
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if isinstance(value, str) and len(value) >= 4:
                out.append(value)
        return out

    def scrub(self, text: str) -> str:
        for secret in self.secret_values():
            text = text.replace(secret, "****")
        return text


class EngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EngineSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Engine(ABC):
    key: ClassVar[str]
    config_model: ClassVar[type[EngineConfig]]
    secret_model: ClassVar[type[EngineSecret]]
    profiles: ClassVar[frozenset[str]] = frozenset()

    @abstractmethod
    async def test_connection(self, ctx: SourceContext) -> TestReport: ...

    @abstractmethod
    async def discover(self, ctx: SourceContext) -> SchemaSnapshot: ...


class ConnectorError(Exception):
    """Raised by engines with a user-safe message (secrets already scrubbed)."""

    def __init__(self, message: str, *, stage: str | None = None) -> None:
        super().__init__(message)
        self.stage = stage


def secret_plaintext(model: BaseModel) -> dict[str, Any]:
    """Dump a secret model with SecretStr values revealed (only for encryption)."""
    out: dict[str, Any] = {}
    for key, value in model:
        out[key] = value.get_secret_value() if isinstance(value, SecretStr) else value
    return out


# ---------------------------------------------------------------- presets


Category = Literal["databases", "warehouses", "saas", "files", "custom"]
PresetStatus = Literal["available", "beta", "coming_soon", "hidden"]


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    name: str
    category: Category
    engine: str
    profile: str | None = None
    status: PresetStatus = "available"
    description: str = ""
    docs_url: str | None = None
    keywords: list[str] = Field(default_factory=list)
    # "Other SQL database"-style presets let the admin pick the dialect.
    profile_choices: list[str] = Field(default_factory=list)
    defaults: dict[str, Any] = Field(default_factory=dict)
    hidden_fields: list[str] = Field(default_factory=list)
    help: str | None = None  # setup guidance shown in the wizard (e.g. read-only user SQL)
    order: int = 100
