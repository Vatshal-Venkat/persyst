"""Query results and conversion of driver values to JSON-safe values."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
import uuid
from typing import Any

from pydantic import BaseModel


class ResultColumn(BaseModel):
    name: str
    type: str | None = None


class QueryResult(BaseModel):
    columns: list[ResultColumn]
    rows: list[list[Any]]
    truncated: bool
    duration_ms: int


def to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, decimal.Decimal):
        # Keep exact precision (money!) as a string; the UI formats it.
        return None if not value.is_finite() else format(value, "f")
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return f"\\x{raw[:32].hex()}{'…' if len(raw) > 32 else ''}"
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    return str(value)


def rows_for_llm(result: QueryResult, max_rows: int = 50, max_chars: int = 8000) -> str:
    """A compact, size-capped view of a result for the model (it never sees everything)."""
    rows = result.rows[:max_rows]
    while True:
        payload = {
            "columns": [c.name for c in result.columns],
            "rows": rows,
            "row_count": len(result.rows),
            "truncated": result.truncated,
            "rows_shown": len(rows),
        }
        text = json.dumps(payload, default=str, separators=(",", ":"))
        if len(text) <= max_chars or not rows:
            return text
        rows = rows[: max(len(rows) // 2, 0)]
