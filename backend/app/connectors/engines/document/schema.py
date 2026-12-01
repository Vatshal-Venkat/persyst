"""Field inference from sample documents, and conversion of documents into result tables."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any

from bson import Binary, Decimal128, Int64, ObjectId, Timestamp

from app.connectors.results import QueryResult, ResultColumn, to_jsonable
from app.connectors.sdk import ColumnInfo

MAX_FIELDS = 300  # per collection
MAX_FIELD_DEPTH = 4  # "a.b.c.d"


def bson_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Int64):
        return "long"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "double"
    if isinstance(value, Decimal128):
        return "decimal"
    if isinstance(value, str):
        return "string"
    if isinstance(value, ObjectId):
        return "objectId"
    if isinstance(value, dt.datetime):
        return "date"
    if isinstance(value, Timestamp):
        return "timestamp"
    if isinstance(value, (Binary, bytes)):
        return "binData"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


class FieldInference:
    """Collects dotted field paths and their types from sample documents.

    Nested documents become dotted paths ("customer.address.city"). Arrays are typed
    "array"; for arrays of documents we descend one level ("items.sku") but not into arrays
    inside those.
    """

    def __init__(self) -> None:
        self.types: dict[str, set[str]] = {}
        self.seen_in: dict[str, int] = {}
        self.docs = 0

    def add(self, doc: Mapping[str, Any]) -> None:
        self.docs += 1
        present: set[str] = set()
        self._walk(doc, "", 1, in_array=False, present=present)
        for path in present:
            self.seen_in[path] = self.seen_in.get(path, 0) + 1

    def _walk(
        self, doc: Mapping[str, Any], prefix: str, depth: int, *, in_array: bool, present: set[str]
    ) -> None:
        for key, value in doc.items():
            if not isinstance(key, str) or not key or key.startswith("$") or "." in key:
                continue  # can't be addressed with a field path
            path = f"{prefix}{key}"
            if path not in self.types:
                if len(self.types) >= MAX_FIELDS:
                    continue
                self.types[path] = set()
            self.types[path].add(bson_type(value))
            present.add(path)
            if depth >= MAX_FIELD_DEPTH:
                continue
            if isinstance(value, Mapping):
                self._walk(value, path + ".", depth + 1, in_array=in_array, present=present)
            elif isinstance(value, list) and not in_array:
                for item in value[:20]:
                    if isinstance(item, Mapping):
                        self._walk(item, path + ".", depth + 1, in_array=True, present=present)

    def columns(self) -> list[ColumnInfo]:
        # sorted() is stable: _id first, then first-seen order.
        paths = sorted(self.types, key=lambda path: path != "_id")
        out = []
        for path in paths:
            kinds = self.types[path] - {"null"} or {"null"}
            nullable = "null" in self.types[path] or self.seen_in.get(path, 0) < self.docs
            out.append(ColumnInfo(name=path, type="|".join(sorted(kinds)), nullable=nullable))
        return out


def infer_columns(docs: Iterable[Mapping[str, Any]]) -> list[ColumnInfo]:
    inference = FieldInference()
    for doc in docs:
        inference.add(doc)
    return inference.columns()


def documents_to_result(
    docs: list[Mapping[str, Any]], max_rows: int, duration_ms: int
) -> QueryResult:
    """Columns are the union of top-level keys in the order first seen; nested values stay
    JSON (ObjectId, Decimal128, dates become strings)."""
    shown = docs[:max_rows]
    names: list[str] = []
    types: dict[str, str] = {}
    for doc in shown:
        for name, value in doc.items():
            if name not in types:
                names.append(name)
                types[name] = "null"
            if types[name] == "null" and value is not None:
                types[name] = bson_type(value)
    rows = [[to_jsonable(doc.get(name)) for name in names] for doc in shown]
    return QueryResult(
        columns=[ResultColumn(name=n, type=types[n]) for n in names],
        rows=rows,
        truncated=len(docs) > max_rows,
        duration_ms=duration_ms,
    )
