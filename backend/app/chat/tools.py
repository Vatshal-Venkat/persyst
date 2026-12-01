"""Turn a user's accessible, exposed sources into LLM tools.

Only exposed objects and visible (non-hidden) columns ever reach the model or the validator.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.connectors.guards.sql_validator import SqlPolicy
from app.connectors.sdk import ExposedItem, SourceContext, SqlQueryEngine, ToolEngine, ToolSpec
from app.llm.base import ToolDef

SET_INTERPRETATION = "set_interpretation"
ASK_CLARIFICATION = "ask_clarifying_question"
DIGEST_MAX_CHARS = 12_000


@dataclass(frozen=True)
class VisibleColumn:
    name: str
    type: str
    description: str | None = None


@dataclass(frozen=True)
class ExposedObject:
    path: str
    kind: str
    description: str | None
    synonyms: tuple[str, ...]
    columns: tuple[VisibleColumn, ...]
    row_estimate: int | None


@dataclass
class SourceTools:
    """A SQL-queried source (databases, uploaded files): list/describe/run_sql tools."""

    source_id: uuid.UUID
    name: str
    slug: str
    engine: SqlQueryEngine
    ctx: SourceContext
    objects: dict[str, ExposedObject]
    max_rows: int

    @property
    def dialect(self) -> str:
        return self.engine.dialect(self.ctx)

    def policy(self) -> SqlPolicy:
        return SqlPolicy(
            dialect=self.dialect,
            default_namespace=self.engine.default_namespace(self.ctx).lower(),
            tables={
                path.lower(): tuple(c.name.lower() for c in obj.columns)
                for path, obj in self.objects.items()
            },
            max_rows=self.max_rows,
        )

    def list_tables(self) -> str:
        return json.dumps(
            [
                {
                    "table": o.path,
                    "kind": o.kind,
                    "description": o.description,
                    "also_called": list(o.synonyms),
                    "approx_rows": o.row_estimate,
                }
                for o in self.objects.values()
            ]
        )

    def describe_table(self, table: str) -> str:
        obj = self.find(table)
        if obj is None:
            return json.dumps(
                {"error": f"Unknown table '{table}'. Available: {sorted(self.objects)}"}
            )
        return json.dumps(
            {
                "table": obj.path,
                "description": obj.description,
                "columns": [
                    {"name": c.name, "type": c.type, "description": c.description}
                    for c in obj.columns
                ],
            }
        )

    def find(self, table: str) -> ExposedObject | None:
        key = table.strip().lower()
        for path, obj in self.objects.items():
            if key in (path.lower(), path.split(".", 1)[-1].lower()):
                return obj
        return None


@dataclass
class ApiSourceTools:
    """A source whose tools come from its engine (REST operations, MCP tools, MongoDB)."""

    source_id: uuid.UUID
    name: str
    slug: str
    engine: ToolEngine
    ctx: SourceContext
    exposed: list[ExposedItem]
    specs: dict[str, ToolSpec]  # action -> spec
    max_rows: int


AnySource = SourceTools | ApiSourceTools


def slugify(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:30] or "source"
    slug, n = base, 2
    while slug in taken:
        slug = f"{base[:27]}_{n}"
        n += 1
    taken.add(slug)
    return slug


@dataclass
class Toolset:
    sources: dict[str, AnySource] = field(default_factory=dict)  # slug -> tools

    def resolve(self, tool_name: str) -> tuple[AnySource, str] | None:
        slug, sep, action = tool_name.partition("__")
        if not sep or slug not in self.sources:
            return None
        return self.sources[slug], action

    def defs(self) -> list[ToolDef]:
        defs = [
            ToolDef(
                name=SET_INTERPRETATION,
                description=(
                    "Before answering a data question, state in one short sentence how you "
                    "understood it (resolve vague terms like 'last quarter' to concrete dates). "
                    "Call this once, first."
                ),
                parameters={
                    "type": "object",
                    "properties": {"question": {"type": "string", "maxLength": 300}},
                    "required": ["question"],
                    "additionalProperties": False,
                },
            ),
            ToolDef(
                name=ASK_CLARIFICATION,
                description=(
                    "Use only when the question is genuinely ambiguous in a way that changes the "
                    "answer (e.g. two different revenue tables). Offer 2-5 short options. "
                    "Do not query after calling this; the user will reply."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "maxLength": 300},
                        "options": {
                            "type": "array",
                            "items": {"type": "string", "maxLength": 120},
                            "minItems": 2,
                            "maxItems": 5,
                        },
                    },
                    "required": ["question", "options"],
                    "additionalProperties": False,
                },
            ),
        ]
        for slug, src in self.sources.items():
            if isinstance(src, ApiSourceTools):
                defs.extend(
                    ToolDef(
                        name=f"{slug}__{spec.action}",
                        description=f"[{src.name}] {spec.description}"[:1024],
                        parameters=spec.parameters,
                    )
                    for spec in src.specs.values()
                )
                continue
            defs.extend(
                [
                    ToolDef(
                        name=f"{slug}__list_tables",
                        description=f"List the tables you may query in '{src.name}'.",
                        parameters={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    ToolDef(
                        name=f"{slug}__describe_table",
                        description=f"Columns and descriptions of one table in '{src.name}'.",
                        parameters={
                            "type": "object",
                            "properties": {"table": {"type": "string"}},
                            "required": ["table"],
                            "additionalProperties": False,
                        },
                    ),
                    ToolDef(
                        name=f"{slug}__run_sql",
                        description=(
                            f"Run ONE read-only {src.dialect} SELECT on '{src.name}'. Only the "
                            "listed tables and columns exist. Prefer aggregates; results over "
                            f"{src.max_rows} rows are cut off. Returns columns and rows as JSON."
                        ),
                        parameters={
                            "type": "object",
                            "properties": {"sql": {"type": "string", "maxLength": 20000}},
                            "required": ["sql"],
                            "additionalProperties": False,
                        },
                    ),
                ]
            )
        return defs

    def digest(self) -> str:
        full = "\n\n".join(
            _source_digest(slug, src, detailed=True) for slug, src in self.sources.items()
        )
        if len(full) <= DIGEST_MAX_CHARS:
            return full
        return "\n\n".join(
            _source_digest(slug, src, detailed=False) for slug, src in self.sources.items()
        )


def _source_digest(slug: str, src: AnySource, *, detailed: bool) -> str:
    if isinstance(src, ApiSourceTools):
        head = f'Source "{src.name}" — tools {slug}__* (call them; there is no SQL here)'
        return head + "\n" + src.engine.digest(src.ctx, src.exposed)
    lines = [f'Source "{src.name}" — tools {slug}__*, SQL dialect: {src.dialect}']
    for obj in src.objects.values():
        head = f"- {obj.path} ({obj.kind}"
        if obj.row_estimate is not None:
            head += f", ~{obj.row_estimate} rows"
        head += ")"
        if obj.description:
            head += f": {obj.description}"
        if obj.synonyms:
            head += f" [also called: {', '.join(obj.synonyms)}]"
        lines.append(head)
        if detailed:
            cols = ", ".join(
                f"{c.name} {c.type}" + (f" ({c.description})" if c.description else "")
                for c in obj.columns
            )
            lines.append(f"  columns: {cols}")
    if not detailed:
        lines.append(f"  (call {slug}__describe_table for columns)")
    return "\n".join(lines)


def parse_arguments(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
