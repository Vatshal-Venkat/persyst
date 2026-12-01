"""Turn JSON responses into tables (columns + rows) for the UI and the model."""

from __future__ import annotations

import json
from typing import Any

from app.connectors.engines.rest.spec import ResultMapping
from app.connectors.results import ResultColumn, to_jsonable

MAX_AUTO_COLUMNS = 40
MAX_CELL_CHARS = 2000
_AUTO_KEYS = ("items", "data", "results", "values", "records", "entries", "issues")


def get_path(obj: Any, path: str | None) -> Any:
    """Dotted path lookup: '$', '$.a.b', 'a.b'. Missing -> None."""
    if not path or path in ("$", "auto"):
        return obj
    cur = obj
    for part in path.removeprefix("$.").split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def extract_items(body: Any, items_path: str) -> tuple[list[Any], bool]:
    """Records in a response. Returns (items, is_list); a single object becomes one record."""
    if items_path == "auto":
        if isinstance(body, list):
            return body, True
        if isinstance(body, dict):
            for key in _AUTO_KEYS:
                if isinstance(body.get(key), list):
                    return body[key], True
            lists = [
                v for v in body.values() if isinstance(v, list) and v and isinstance(v[0], dict)
            ]
            if len(lists) == 1:
                return lists[0], True
        return ([body] if body is not None else []), False
    found = get_path(body, items_path)
    if isinstance(found, list):
        return found, True
    return ([found] if found is not None else []), False


def cell(value: Any) -> Any:
    if isinstance(value, list) and all(
        v is None or isinstance(v, (str, int, float, bool)) for v in value
    ):
        value = ", ".join("" if v is None else str(v) for v in value)
    elif isinstance(value, (dict, list)):
        value = json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"))
    value = to_jsonable(value)
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        value = value[:MAX_CELL_CHARS] + "…"
    return value


def _flatten(record: Any, prefix: str = "", depth: int = 0) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {prefix or "value": record}
    out: dict[str, Any] = {}
    for key, value in record.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict) and depth < 1 and value:
            out.update(_flatten(value, name, depth + 1))
        else:
            out[name] = value
    return out


def _type_of(values: list[Any]) -> str | None:
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            return "boolean"
        if isinstance(v, int):
            return "integer"
        if isinstance(v, float):
            return "number"
        return "string"
    return None


def to_table(
    items: list[Any], mapping: ResultMapping
) -> tuple[list[ResultColumn], list[list[Any]]]:
    names: list[str] = []
    if mapping.columns:
        names = [c.name for c in mapping.columns]
        rows = [[cell(get_path(item, c.path)) for c in mapping.columns] for item in items]
    else:
        flat = [_flatten(item) for item in items]
        for record in flat[:50]:
            for key in record:
                if key not in names and len(names) < MAX_AUTO_COLUMNS:
                    names.append(key)
        rows = [[cell(record.get(name)) for name in names] for record in flat]
    columns = [
        ResultColumn(name=name, type=_type_of([row[i] for row in rows]))
        for i, name in enumerate(names)
    ]
    return columns, rows
