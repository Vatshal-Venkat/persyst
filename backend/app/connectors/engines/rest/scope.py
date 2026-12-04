"""Keep model-written queries (Jira JQL, GitHub search) inside the exposed projects/repos.

Both are defence in depth: the query is restricted before sending, and results outside the
exposed scope are dropped afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.connectors.sdk import ToolRejected

MAX_JQL_CHARS = 2000
MAX_SEARCH_CHARS = 256
MAX_INJECTED_REPOS = 20

# ---------------------------------------------------------------- Jira JQL

_ORDER_BY = re.compile(r"\border\s+by\b", re.IGNORECASE)


def _scan_jql(jql: str) -> int | None:
    """Check quotes/parentheses; return the index of a top-level ORDER BY (or None)."""
    depth = 0
    quote: str | None = None
    i = 0
    order_at: int | None = None
    while i < len(jql):
        ch = jql[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == "\\":
            # JQL also honours escapes in unquoted text; refuse them rather than guess.
            raise ToolRejected("jql_rejected", "Backslashes are only allowed inside quotes.")
        elif ch in "\"'":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ToolRejected("jql_rejected", "The JQL has an unmatched ')'.")
        elif depth == 0 and order_at is None and ch in "oO":
            m = _ORDER_BY.match(jql, i)
            if m and (i == 0 or not (jql[i - 1].isalnum() or jql[i - 1] == "_")):
                order_at = i
        i += 1
    if quote:
        raise ToolRejected("jql_rejected", "The JQL has an unterminated quote.")
    if depth != 0:
        raise ToolRejected("jql_rejected", "The JQL has unbalanced parentheses.")
    return order_at


def restrict_jql(jql: str, project_keys: Iterable[str]) -> str:
    """`project in ("A","B") AND (<jql>) ORDER BY ...` — the user part can't widen the scope."""
    keys = sorted(set(project_keys))
    if not keys:
        raise ToolRejected("scope", "No Jira projects are exposed for this source.")
    jql = (jql or "").strip()
    if len(jql) > MAX_JQL_CHARS:
        raise ToolRejected("jql_rejected", "The JQL is too long.")
    if any(c in jql for c in "\0\r"):
        raise ToolRejected("jql_rejected", "The JQL contains invalid characters.")
    order_at = _scan_jql(jql)
    where, order = (jql, "") if order_at is None else (jql[:order_at], jql[order_at:])
    where = where.strip()
    # ORDER BY must be the tail and must not carry another clause.
    if order and ("(" in order or ")" in order or re.search(r"\b(and|or|not)\b", order, re.I)):
        raise ToolRejected("jql_rejected", "ORDER BY must only list fields.")
    scope = "project in (" + ", ".join(f'"{k}"' for k in keys) + ")"
    out = f"{scope} AND ({where})" if where else scope
    return f"{out} {order.strip()}" if order else out


def issue_project(key: Any) -> str | None:
    if isinstance(key, str) and "-" in key:
        return key.rsplit("-", 1)[0]
    return None


# ---------------------------------------------------------------- GitHub search

# Qualifiers that select where to search; the engine sets these itself.
_SCOPE_QUALIFIER = re.compile(
    r"(^|[\s(])-?(repo|org|user|owner|repository|repository_id|org_id|user_id)\s*:",
    re.IGNORECASE,
)
_BOOLEAN = re.compile(r"(^|\s)(AND|OR|NOT)(\s|$)")
_KIND = re.compile(r"(^|\s)(is|type)\s*:\s*(issue|pr|pull-request|pullrequest)\b", re.IGNORECASE)


def restrict_github_search(query: str, repos: list[str]) -> str:
    """Append repo: qualifiers for `repos`; refuse anything that could widen the search."""
    q = (query or "").strip()
    if not q:
        raise ToolRejected("search_rejected", "The search query is empty.")
    if len(q) > MAX_SEARCH_CHARS:
        raise ToolRejected("search_rejected", "The search query is too long (max 256 chars).")
    if any(c in q for c in "\0\r\n"):
        raise ToolRejected("search_rejected", "The search query contains invalid characters.")
    if _SCOPE_QUALIFIER.search(q):
        raise ToolRejected(
            "scope",
            "Don't use repo:, org: or user: qualifiers; pass the `repo` parameter instead "
            "(searches are limited to the exposed repositories).",
        )
    if _BOOLEAN.search(q) or "(" in q or ")" in q:
        raise ToolRejected(
            "search_rejected",
            "AND/OR/NOT and parentheses aren't supported here; use plain terms and qualifiers.",
        )
    if not _KIND.search(q):
        raise ToolRejected(
            "search_rejected",
            "GitHub needs the query to say what to search: add is:issue or is:pr.",
        )
    if not repos:
        raise ToolRejected("scope", "No repositories are exposed for this source.")
    if len(repos) > MAX_INJECTED_REPOS:
        raise ToolRejected(
            "scope",
            f"Too many repositories to search at once; pass the `repo` parameter "
            f"(one of the {len(repos)} exposed repositories).",
        )
    return q + " " + " ".join(f"repo:{r}" for r in repos)


def restrict_github_code_search(query: str, repos: list[str]) -> str:
    """Code search: same guards as issue search (no repo:/org:/user:, no boolean tricks),
    then repo: qualifiers for the exposed repositories. Code qualifiers like path:,
    language:, filename: and extension: are fine: they can only narrow the search."""
    q = (query or "").strip()
    if not q:
        raise ToolRejected("search_rejected", "The search query is empty.")
    if len(q) > MAX_SEARCH_CHARS:
        raise ToolRejected("search_rejected", "The search query is too long (max 256 chars).")
    if any(c in q for c in "\0\r\n"):
        raise ToolRejected("search_rejected", "The search query contains invalid characters.")
    if _SCOPE_QUALIFIER.search(q):
        raise ToolRejected(
            "scope",
            "Don't use repo:, org: or user: qualifiers; pass the `repo` parameter instead "
            "(searches are limited to the exposed repositories).",
        )
    if _BOOLEAN.search(q) or "(" in q or ")" in q:
        raise ToolRejected(
            "search_rejected",
            "AND/OR/NOT and parentheses aren't supported here; use plain terms and qualifiers.",
        )
    if not repos:
        raise ToolRejected("scope", "No repositories are exposed for this source.")
    if len(repos) > MAX_INJECTED_REPOS:
        raise ToolRejected(
            "scope",
            f"Too many repositories to search at once; pass the `repo` parameter "
            f"(one of the {len(repos)} exposed repositories).",
        )
    return q + " " + " ".join(f"repo:{r}" for r in repos)


def github_repo_of(item: Any) -> str | None:
    """'owner/name' of a search result (issue search: repository_url; code search:
    repository.full_name)."""
    if not isinstance(item, dict):
        return None
    repo = item.get("repository")
    full_name = repo.get("full_name") if isinstance(repo, dict) else None
    if isinstance(full_name, str):
        return full_name.lower()
    url = item.get("repository_url")
    if isinstance(url, str) and "/repos/" in url:
        return url.split("/repos/", 1)[1].strip("/").lower()
    return None
