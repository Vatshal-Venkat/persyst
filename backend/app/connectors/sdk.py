"""Connector SDK: the contract every engine implements, plus shared types.

An *engine* is code for a family of systems (SQL, REST, MCP, ...). A *preset* is a YAML
catalog entry that specializes an engine (PostgreSQL, Supabase, Jira, ...). A *source* is
one configured connection in a tenant.
"""

from __future__ import annotations

import hashlib
import json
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
    # Engine-specific facts the tools need (operation method/path/params, MCP inputSchema and
    # annotations, ...). Part of the snapshot, so changes show up as drift.
    meta: dict[str, Any] = Field(default_factory=dict)
    # True for objects whose exposure needs an explicit admin confirmation ("this does not
    # modify data"), e.g. MCP tools without readOnlyHint or REST POST operations.
    requires_confirmation: bool = False

    @property
    def drift_gated(self) -> bool:
        """Exposures of these objects are honoured only while the fingerprint matches:
        tools from untrusted servers (MCP) and anything the admin had to confirm."""
        return self.kind in ("tool", "operation") or self.requires_confirmation

    def fingerprint(self) -> str:
        """Hash of everything that defines what calling this object does. An exposure is
        only honoured while the object's fingerprint matches the one confirmed by the admin,
        so a changed tool (drift) is never silently used."""
        payload = json.dumps(
            {
                "kind": self.kind,
                "columns": [c.model_dump() for c in self.columns],
                "meta": self.meta,
                "requires_confirmation": self.requires_confirmation,
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(payload.encode()).hexdigest()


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
    # The preset this source was created from (engine-specific data lives in preset.spec).
    preset: Preset | None = None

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

    def check_preset(self, preset: Preset) -> None:
        """Validate a preset's engine-specific `spec` at startup; raise ValueError."""
        if preset.spec:
            raise ValueError(f"engine {self.key!r} does not take a preset spec")


class ConnectorError(Exception):
    """Raised by engines with a user-safe message (secrets already scrubbed)."""

    def __init__(self, message: str, *, stage: str | None = None) -> None:
        super().__init__(message)
        self.stage = stage


class ToolRejected(Exception):
    """The model's tool call failed validation; nothing was sent to the customer system.
    The message is shown to the model (so it can fix the call) and to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- LLM tools


@dataclass(frozen=True)
class ExposedColumn:
    name: str
    type: str
    description: str | None = None


@dataclass(frozen=True)
class ExposedItem:
    """One admin-exposed object as engines see it at chat time (hidden columns removed)."""

    path: str
    kind: str
    name: str
    description: str | None  # admin's description (falls back to the discovered one)
    synonyms: tuple[str, ...]
    columns: tuple[ExposedColumn, ...]
    row_estimate: int | None
    meta: dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    """A tool an engine offers for one source. The chat layer namespaces it as
    `<source_slug>__<action>`; `action` must match ^[a-z][a-z0-9_]{0,31}$."""

    action: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (object); args are validated against it in code


@dataclass(frozen=True)
class ToolRun:
    result: Any  # app.connectors.results.QueryResult (kept Any to avoid an import cycle)
    # Human-readable description of what was actually executed, shown in the UI and stored
    # as tool_executions.rendered_query, e.g. "GET /rest/api/3/search/jql?jql=...".
    # Must never contain secrets.
    display_query: str


class ToolEngine(Engine):
    """Engines whose LLM tools are not SQL: REST, MCP, documents (MongoDB).

    Invariant 3 applies: everything in `args` is untrusted model output. Validate it against
    the tool's schema and the exposure in code before touching the customer system.
    """

    @abstractmethod
    def build_tools(self, ctx: SourceContext, exposed: list[ExposedItem]) -> list[ToolSpec]: ...

    @abstractmethod
    async def call_tool(
        self,
        ctx: SourceContext,
        action: str,
        args: dict[str, Any],
        exposed: list[ExposedItem],
        *,
        max_rows: int,
    ) -> ToolRun:
        """Raise ToolRejected for invalid calls, ConnectorError for runtime failures."""
        ...

    def digest(self, ctx: SourceContext, exposed: list[ExposedItem]) -> str:
        """Short description of what this source offers, for the system prompt."""
        lines = []
        for item in exposed:
            line = f"- {item.path} ({item.kind})"
            if item.description:
                line += f": {item.description[:300]}"
            if item.synonyms:
                line += f" [also called: {', '.join(item.synonyms)}]"
            lines.append(line)
        return "\n".join(lines)


class SqlQueryEngine(Engine):
    """Engines queried with validated SQL (SQL databases, uploaded files via DuckDB)."""

    @abstractmethod
    def dialect(self, ctx: SourceContext) -> str: ...

    @abstractmethod
    def default_namespace(self, ctx: SourceContext) -> str: ...

    @abstractmethod
    async def run_query(self, ctx: SourceContext, sql: str, max_rows: int) -> Any:
        """Execute an already-validated SELECT; return a QueryResult."""
        ...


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
    # Relabel engine form fields for this tool, e.g. {"password": "API token"}.
    field_labels: dict[str, str] = Field(default_factory=dict)
    # Config/secret fields that are optional on the engine but required for this tool
    # (e.g. GitHub's token). Marked required in the form and enforced by the API.
    required_fields: list[str] = Field(default_factory=list)
    # Engine-specific data (REST tools/discovery, MCP server URL, ...), checked by
    # Engine.check_preset at startup.
    spec: dict[str, Any] = Field(default_factory=dict)
