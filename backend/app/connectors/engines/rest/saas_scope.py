"""Scope rules for the beta SaaS presets (Confluence CQL). Kept apart from scope.py (Jira/GitHub).

Same idea as JQL: the model's CQL is wrapped as `space in (...) AND (<cql>)` after checking
quotes/parentheses, so it can't widen the scope; results outside the spaces are dropped too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.connectors.engines.rest.scope import _scan_jql
from app.connectors.sdk import ToolRejected

MAX_CQL_CHARS = 2000
_CONTENT_ID = re.compile(r"^[0-9]{1,20}$")


def _space_clause(spaces: Iterable[str]) -> str:
    keys = sorted(set(spaces))
    if not keys:
        raise ToolRejected("scope", "No Confluence spaces are exposed for this source.")
    for key in keys:
        if '"' in key or "\\" in key:
            raise ToolRejected("scope", "Invalid space key.")
    return "space in (" + ", ".join(f'"{k}"' for k in keys) + ")"


def restrict_cql(cql: str, spaces: Iterable[str]) -> str:
    scope = _space_clause(spaces)
    cql = (cql or "").strip()
    if len(cql) > MAX_CQL_CHARS:
        raise ToolRejected("cql_rejected", "The CQL is too long.")
    if any(c in cql for c in "\0\r"):
        raise ToolRejected("cql_rejected", "The CQL contains invalid characters.")
    try:
        order_at = _scan_jql(cql)  # CQL shares JQL's quoting/parenthesis/ORDER BY rules
    except ToolRejected as exc:
        raise ToolRejected("cql_rejected", exc.message.replace("JQL", "CQL")) from None
    where, order = (cql, "") if order_at is None else (cql[:order_at], cql[order_at:])
    where = where.strip()
    if order and ("(" in order or ")" in order or re.search(r"\b(and|or|not)\b", order, re.I)):
        raise ToolRejected("cql_rejected", "ORDER BY must only list fields.")
    out = f"{scope} AND ({where})" if where else scope
    return f"{out} {order.strip()}" if order else out


def content_id_cql(value: Any, spaces: Iterable[str]) -> str:
    text = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not _CONTENT_ID.match(text):
        raise ToolRejected("scope", "The page id must be numeric.")
    return f"{_space_clause(spaces)} AND id = {text}"
