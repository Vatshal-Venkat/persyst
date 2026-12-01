"""Pure conversions: MCP tools → ObjectInfo, CallToolResult → QueryResult.

Everything here handles untrusted server data: names, descriptions and schemas are
length-capped, and results are capped by rows and size. Nothing is ever fetched from a
URI a server returns.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

import mcp_types as types

from app.connectors.engines.mcp.transport import cap_text
from app.connectors.guards.args import check_schema
from app.connectors.results import QueryResult, ResultColumn, to_jsonable
from app.connectors.sdk import ObjectInfo

MAX_TOOLS = 200
MAX_PAGES = 20
MAX_NAME = 128
MAX_DESCRIPTION = 1000
MAX_TITLE = 200
MAX_SCHEMA_CHARS = 20_000
MAX_CELL_CHARS = 2000
MAX_COLUMNS = 100

_ACTION = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


# ---------------------------------------------------------------- discovery


def sanitize_action(name: str) -> str:
    """'searchIssues' → 'search_issues', 'repo.list-files' → 'repo_list_files'."""
    snake = _CAMEL.sub("_", name).lower()
    snake = re.sub(r"[^a-z0-9]+", "_", snake)
    snake = re.sub(r"_+", "_", snake).strip("_")
    if not snake or not snake[0].isalpha():
        snake = f"t_{snake}".rstrip("_")
    return snake


def _hashed(name: str, base: str) -> str:
    digest = hashlib.sha256(name.encode()).hexdigest()[:6]
    return f"{base[:25].rstrip('_')}_{digest}"


def assign_actions(names: list[str]) -> dict[str, str]:
    """Deterministic tool name → action. Names whose sanitized form is too long or collides
    with another tool's get a short hash suffix of their original name."""
    base = {n: sanitize_action(n) for n in names}
    counts: dict[str, int] = {}
    for b in base.values():
        counts[b] = counts.get(b, 0) + 1
    out: dict[str, str] = {}
    for name in sorted(names):
        action = base[name]
        if len(action) > 32 or counts[action] > 1:
            action = _hashed(name, action)
        out[name] = action
    if len(set(out.values())) != len(out):  # a hash collision; vanishingly unlikely
        raise ValueError("couldn't assign unique tool actions")
    assert all(_ACTION.match(a) for a in out.values())  # noqa: S101
    return out


MAX_PATTERN = 200
_META_SCHEMA = re.compile(r"^https?://json-schema\.org/[A-Za-z0-9/_.-]*#?$")


def _unsafe_keyword(node: Any) -> str | None:
    """Anything that could make a validator fetch a URL (or a huge regex): external
    $ref/$dynamicRef, URL $id/$schema other than the standard meta-schemas."""
    if isinstance(node, list):
        return next((p for p in map(_unsafe_keyword, node) if p), None)
    if not isinstance(node, dict):
        return None
    for key in ("$ref", "$dynamicRef"):
        ref = node.get(key)
        if ref is not None and not (isinstance(ref, str) and ref.startswith("#")):
            return f"{key} must be a local '#...' reference"
    for key in ("$id", "$schema"):
        value = node.get(key)
        if value is not None and not (isinstance(value, str) and _META_SCHEMA.match(value)):
            return f"{key} pointing outside the schema isn't allowed"
    pattern = node.get("pattern")
    if isinstance(pattern, str) and len(pattern) > MAX_PATTERN:
        return "pattern is too long"
    return next((p for p in map(_unsafe_keyword, node.values()) if p), None)


def schema_problem(schema: dict[str, Any]) -> str | None:
    if len(json.dumps(schema, default=str)) > MAX_SCHEMA_CHARS:
        return "input schema is too large"
    unsafe = _unsafe_keyword(schema)
    if unsafe:
        return unsafe
    try:
        check_schema(schema)
    except Exception as exc:
        return str(exc)[:200]
    return None


def tool_objects(tools: list[types.Tool]) -> list[ObjectInfo]:
    usable = [t for t in tools if t.name and len(t.name) <= MAX_NAME and t.name.isprintable()]
    seen: set[str] = set()
    unique = []
    for tool in usable:  # a server listing the same name twice: keep the first
        if tool.name not in seen:
            seen.add(tool.name)
            unique.append(tool)
    actions = assign_actions([t.name for t in unique])
    return [_tool_object(t, actions[t.name]) for t in sorted(unique, key=lambda t: t.name)]


def _tool_object(tool: types.Tool, action: str) -> ObjectInfo:
    schema = copy.deepcopy(tool.input_schema) if isinstance(tool.input_schema, dict) else {}
    schema.setdefault("type", "object")
    annotations = (
        tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else {}
    )
    title_raw = tool.title or (tool.annotations.title if tool.annotations else None)
    title = cap_text(title_raw, MAX_TITLE) if title_raw else None
    description = cap_text(tool.description, MAX_DESCRIPTION) if tool.description else None
    meta: dict[str, Any] = {
        "tool_name": tool.name,
        "action": action,
        "title": title,
        "description": description,
        "input_schema": schema,
        "annotations": annotations,
    }
    problem = schema_problem(schema)
    if problem:
        meta["invalid"] = problem
    return ObjectInfo(
        path=tool.name,
        kind="tool",
        name=title or tool.name,
        description=description,
        meta=meta,
        # Hints from an untrusted server: only an explicit readOnlyHint=true skips the
        # admin's "this tool doesn't modify data" confirmation.
        requires_confirmation=annotations.get("readOnlyHint") is not True,
    )


# ---------------------------------------------------------------- results


def _cell(value: Any) -> Any:
    value = to_jsonable(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        value = value[: MAX_CELL_CHARS - 1] + "…"
    return value


def _flatten(record: dict[str, Any]) -> dict[str, Any]:
    """One level: {"user": {"login": "x"}} → {"user.login": "x"}; deeper values stay JSON."""
    out: dict[str, Any] = {}
    for key, value in record.items():
        if isinstance(value, dict) and value:
            for sub, inner in value.items():
                out[f"{key}.{sub}"] = inner
        else:
            out[str(key)] = value
    return out


def _records(data: Any) -> list[dict[str, Any]]:
    """Structured JSON → records. A dict wrapping one list of objects ({"items": [...]})
    is unwrapped; a plain dict is one record; scalars become a 'value' column."""
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) == 1 and lists[0] and all(isinstance(i, dict) for i in lists[0]):
            data = lists[0]
        else:
            return [_flatten(data)]
    if isinstance(data, list):
        return [_flatten(i) if isinstance(i, dict) else {"value": i} for i in data]
    return [{"value": data}]


def _from_records(records: list[dict[str, Any]], max_rows: int, max_chars: int) -> QueryResult:
    columns: list[str] = []
    for rec in records[: max_rows + 1]:
        for key in rec:
            if key not in columns and len(columns) < MAX_COLUMNS:
                columns.append(key)
    rows: list[list[Any]] = []
    size = 0
    truncated = len(records) > max_rows
    for rec in records[:max_rows]:
        row = [_cell(rec.get(c)) for c in columns]
        size += len(json.dumps(row, default=str))
        if size > max_chars:
            truncated = True
            break
        rows.append(row)
    return QueryResult(
        columns=[ResultColumn(name=c) for c in columns],
        rows=rows,
        truncated=truncated,
        duration_ms=0,
    )


def _block_text(block: Any) -> str:
    if isinstance(block, types.TextContent):
        return block.text
    if isinstance(block, types.ImageContent):
        return f"[image: {cap_text(block.mime_type, 100)}]"
    if isinstance(block, types.AudioContent):
        return f"[audio: {cap_text(block.mime_type, 100)}]"
    if isinstance(block, types.ResourceLink):
        return f"[resource link: {cap_text(block.name or str(block.uri), 200)} (not fetched)]"
    if isinstance(block, types.EmbeddedResource):
        res = block.resource
        if isinstance(res, types.TextResourceContents):
            return res.text
        return "[binary resource (not shown)]"
    return f"[{cap_text(str(getattr(block, 'type', 'unknown')), 50)} content]"


def _parse_json(text: str) -> Any:
    stripped = text.strip()
    if stripped[:1] not in ("[", "{"):
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        return None


def error_text(result: types.CallToolResult) -> str:
    texts = [_block_text(b) for b in result.content]
    return cap_text(" ".join(t for t in texts if t) or "no details", 500)


def to_result(result: types.CallToolResult, *, max_rows: int, max_chars: int) -> QueryResult:
    """Map a successful tool result to a table."""
    if result.structured_content is not None:
        return _from_records(_records(result.structured_content), max_rows, max_chars)
    blocks = list(result.content)
    if len(blocks) == 1 and isinstance(blocks[0], types.TextContent):
        parsed = _parse_json(blocks[0].text)
        if isinstance(parsed, (dict, list)):
            return _from_records(_records(parsed), max_rows, max_chars)
    return _from_records([{"content": _block_text(b)} for b in blocks], max_rows, max_chars)
