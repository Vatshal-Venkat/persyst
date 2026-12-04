"""Declarative REST operations: the preset `spec` schema and the operation model shared by
presets, OpenAPI imports and the manual endpoint builder.

An operation is stored in the discovery snapshot as `ObjectInfo.meta`, so everything that
defines what a call does is part of its fingerprint (drift shows up for review).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.connectors.engines.rest.models import ACTION_RE, check_header_name
from app.connectors.guards.args import check_schema

PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,63})\}")
_FULL_PLACEHOLDER = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]{0,63})\}$")
_DOTTED = re.compile(r"^(\$|\$\.)?[A-Za-z0-9_@\-]+(\.[A-Za-z0-9_@\-]+)*$|^\$$|^auto$")

LIMIT_PARAM = "max_results"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def placeholder(value: str) -> str | None:
    """'{name}' -> 'name'; literals -> None."""
    m = _FULL_PLACEHOLDER.match(value)
    return m.group(1) if m else None


def check_path_template(path: str) -> list[str]:
    if not path.startswith("/") or len(path) > 500:
        raise ValueError(f"path must start with / (got {path!r})")
    if any(c in path for c in "?#\\ \t\r\n") or "//" in path:
        raise ValueError(f"invalid characters in path {path!r}")
    if any(seg in (".", "..") for seg in path.split("/")):
        raise ValueError(f"path {path!r} can't contain . or .. segments")
    rest = PLACEHOLDER.sub("", path)
    if "{" in rest or "}" in rest:
        raise ValueError(f"malformed placeholder in path {path!r}")
    return PLACEHOLDER.findall(path)


def check_dotted(path: str) -> str:
    if not _DOTTED.match(path):
        raise ValueError(f"invalid JSON path {path!r}; use e.g. $.items or fields.status.name")
    return path


class RequestTemplate(_Strict):
    method: Literal["GET", "POST"] = "GET"
    path: str
    # Query parameters: a literal value, or exactly "{param}" (omitted when the param is unset).
    query: dict[str, str] = Field(default_factory=dict)
    # POST only: the tool param whose (object) value is sent as the JSON body.
    body: str | None = None
    # POST only: top-level JSON body fields. A value that is exactly "{param}" is filled from
    # that param (omitted when unset); anything else is sent literally.
    body_fields: dict[str, Any] = Field(default_factory=dict)
    # Path params that may hold several segments (a file path like "app/core/config.py").
    # Each segment is still validated and percent-encoded on its own: no "", ".", ".." or "\\".
    segments: list[str] = Field(default_factory=list)

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        check_path_template(value)
        return value

    @model_validator(mode="after")
    def _segments(self) -> RequestTemplate:
        in_path = set(PLACEHOLDER.findall(self.path))
        for name in self.segments:
            if name not in in_path:
                raise ValueError(f"segments: {name!r} isn't a path placeholder")
        return self

    def placeholders(self) -> set[str]:
        names = set(PLACEHOLDER.findall(self.path))
        names.update(p for v in self.query.values() if (p := placeholder(v)))
        if self.body:
            names.add(self.body)
        names.update(
            p for v in self.body_fields.values() if isinstance(v, str) and (p := placeholder(v))
        )
        return names


class ColumnMap(_Strict):
    name: str = Field(min_length=1, max_length=64)
    path: str
    # html_text: strip HTML (e.g. Confluence page bodies) to plain text.
    # base64_lines: decode base64 file content (GitHub contents API) and number the lines,
    #               so answers can cite "config.py, lines 12-40".
    format: Literal["raw", "html_text", "base64_lines"] = "raw"
    # Longer cap than the default cell limit (e.g. page bodies).
    max_chars: int | None = Field(None, ge=1, le=20000)

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return check_dotted(value)


class ResultMapping(_Strict):
    # Where the records are: "$" (the whole body), "$.issues", "data.items", or "auto".
    items: str = "auto"
    # Fixed columns; when empty, records are flattened automatically.
    columns: list[ColumnMap] = Field(default_factory=list, max_length=60)

    @field_validator("items")
    @classmethod
    def _items(cls, value: str) -> str:
        return check_dotted(value)


class Pagination(_Strict):
    """How to fetch more pages (bounded by the row cap and MAX_PAGES).

    page:       page_param=1,2,3...; stop on a short page.
    offset:     start_param=0,n,2n...; stop on a short page or when last_field is true.
    next_token: send the response's token_field back as token_param; stop when absent.
                With token_from_link, token_field is a "next" URL and the token is its
                token_param query value (Confluence `_links.next`).
    location:   where size/page/token params go: the query string or the JSON body (POST
                searches such as Notion's start_cursor or HubSpot's after).
    """

    type: Literal["none", "page", "offset", "next_token"] = "none"
    size_param: str | None = None
    size: int = Field(50, ge=1, le=1000)
    page_param: str | None = None
    start_param: str | None = None
    token_param: str | None = None
    token_field: str | None = None
    last_field: str | None = None
    token_from_link: bool = False
    location: Literal["query", "body"] = "query"

    @model_validator(mode="after")
    def _check(self) -> Pagination:
        needed = {
            "none": [],
            "page": ["page_param"],
            "offset": ["start_param"],
            "next_token": ["token_param", "token_field"],
        }[self.type]
        for name in needed:
            if not getattr(self, name):
                raise ValueError(f"pagination type {self.type!r} needs {name}")
        for name in ("token_field", "last_field"):
            value = getattr(self, name)
            if value:
                check_dotted(value)
        return self


class ScopeRule(_Strict):
    """How a tool is kept inside the admin's exposed scope objects (repos, projects).

    param:          the param must be one of the exposed scope ids.
    github_search:  `param` is a GitHub search query; repo:/org:/user: qualifiers are refused
                    and repo: qualifiers for the exposed repos (or `repo_param`) are injected;
                    results outside the exposed repos are dropped.
    github_code_search: the same for GitHub code search (no is:issue/is:pr needed).
    jql:            `param` is JQL; it is wrapped as `project in (...) AND (<jql>)`; results
                    outside the exposed projects are dropped.
    jira_issue_key: the issue key's project prefix must be an exposed project.
    cql:            `param` is Confluence CQL; wrapped as `space in (...) AND (<cql>)`
                    (`repo_param` optionally narrows to one exposed space); results outside
                    the exposed spaces (space.key) are dropped.
    cql_content_id: `param` is a numeric content id; it is rewritten to the scoped CQL
                    `space in (...) AND id = <id>`.
    result_field:   every result record's `field` must be an exposed id; others are dropped
                    (a single-object call is refused). `param`, if set, is only checked to be
                    a string (e.g. a page id); use for APIs that can't filter by scope.
    unscoped:       the tool doesn't touch scope objects (e.g. a user/owner directory).
    """

    type: Literal[
        "param",
        "github_search",
        "github_code_search",
        "jql",
        "jira_issue_key",
        "cql",
        "cql_content_id",
        "result_field",
        "unscoped",
    ]
    param: str | None = None
    repo_param: str | None = None
    field: str | None = None

    @model_validator(mode="after")
    def _check(self) -> ScopeRule:
        if self.type not in ("result_field", "unscoped") and not self.param:
            raise ValueError(f"scope rule {self.type!r} needs param")
        if self.type == "result_field":
            if not self.field:
                raise ValueError("scope rule 'result_field' needs field")
            check_dotted(self.field)
        if self.repo_param and self.type not in ("github_search", "github_code_search", "cql"):
            raise ValueError(f"scope rule {self.type!r} doesn't take repo_param")
        return self


class Operation(_Strict):
    name: str
    description: str = Field("", max_length=2000)
    request: RequestTemplate
    params: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "additionalProperties": False}
    )
    result: ResultMapping = Field(default_factory=ResultMapping)
    pagination: Pagination = Field(default_factory=Pagination)
    scope: list[ScopeRule] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not ACTION_RE.match(value):
            raise ValueError(f"invalid tool name {value!r} (lowercase, digits, _; max 32)")
        return value

    @model_validator(mode="after")
    def _check(self) -> Operation:
        check_schema(self.params)
        props: dict[str, Any] = self.params.get("properties", {})
        if self.params.get("additionalProperties", True) is not False:
            raise ValueError(f"{self.name}: params must set additionalProperties: false")
        for name in self.request.placeholders():
            if name not in props:
                raise ValueError(f"{self.name}: placeholder {{{name}}} is not a declared param")
        if (self.request.body or self.request.body_fields) and self.request.method != "POST":
            raise ValueError(f"{self.name}: only POST operations take a body")
        for rule in self.scope:
            for ref in (rule.param, rule.repo_param):
                if ref and ref not in props:
                    raise ValueError(f"{self.name}: scope rule names unknown param {ref!r}")
        if LIMIT_PARAM in props:
            raise ValueError(f"{self.name}: {LIMIT_PARAM!r} is reserved for the row limit")
        return self

    @property
    def path_scope_params(self) -> set[str]:
        """Params validated against exposed ids; they may span path segments (owner/repo)."""
        return {r.param for r in self.scope if r.type == "param" and r.param}


class DiscoverySpec(_Strict):
    """Lists scope objects (Jira projects, GitHub repos) for the admin to expose."""

    label: str = "project"  # what one object is called in the UI ("repository")
    request: RequestTemplate | None = None
    # A fixed list of scope objects instead of a request (e.g. HubSpot object types).
    static_items: list[dict[str, str]] = Field(default_factory=list, max_length=200)
    items: str = "$"
    id_field: str
    name_field: str | None = None
    description_field: str | None = None
    # Ids are used in URLs and queries, so they must match this pattern.
    id_pattern: str
    pagination: Pagination = Field(default_factory=Pagination)
    max_items: int = Field(500, ge=1, le=2000)

    @field_validator("items", "id_field", "name_field", "description_field")
    @classmethod
    def _dotted(cls, value: str | None) -> str | None:
        return check_dotted(value) if value else value

    @field_validator("id_pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        if not (value.startswith("^") and value.endswith("$")):
            raise ValueError("id_pattern must be anchored (^...$)")
        re.compile(value)
        return value

    @model_validator(mode="after")
    def _check(self) -> DiscoverySpec:
        if (self.request is None) == (not self.static_items):
            raise ValueError("discovery needs exactly one of request or static_items")
        if self.request is not None and self.request.placeholders():
            raise ValueError("the discovery request can't use placeholders")
        pattern = re.compile(self.id_pattern)
        for item in self.static_items:
            if not pattern.match(str(item.get(self.id_field, ""))):
                raise ValueError(f"static item {item!r} doesn't match id_pattern")
        return self


class TestSpec(_Strict):
    __test__ = False  # not a pytest class

    request: RequestTemplate
    # e.g. GitHub classic tokens report their scopes in X-OAuth-Scopes.
    scopes_header: str | None = None
    write_scopes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> TestSpec:
        if self.request.method != "GET" or self.request.placeholders():
            raise ValueError("the test request must be a plain GET")
        return self


class ResponseCheck(_Strict):
    """APIs that answer HTTP 200 with an error flag (Slack: {"ok": false, "error": "..."})."""

    ok_field: str
    error_field: str | None = None

    @field_validator("ok_field", "error_field")
    @classmethod
    def _dotted(cls, value: str | None) -> str | None:
        return check_dotted(value) if value else value


class PresetSpec(_Strict):
    # Static, non-secret headers (e.g. Accept, API version).
    headers: dict[str, str] = Field(default_factory=dict)
    response_check: ResponseCheck | None = None
    # The configured base URL must match this (e.g. Jira Cloud site URLs).
    base_url_pattern: str | None = None
    base_url_hint: str | None = None
    test: TestSpec | None = None
    discovery: DiscoverySpec | None = None
    tools: list[Operation] = Field(default_factory=list)

    @field_validator("headers")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        for name in value:
            check_header_name(name)
        return value

    @field_validator("base_url_pattern")
    @classmethod
    def _pattern(cls, value: str | None) -> str | None:
        if value is not None:
            if not (value.startswith("^") and value.endswith("$")):
                raise ValueError("base_url_pattern must be anchored (^...$)")
            re.compile(value)
        return value

    @model_validator(mode="after")
    def _check(self) -> PresetSpec:
        names = [t.name for t in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("duplicate tool names")
        for tool in self.tools:
            if self.discovery is not None and not tool.scope:
                raise ValueError(
                    f"{tool.name}: presets with scope objects need a scope rule on every tool"
                )
            if self.discovery is None and tool.scope:
                raise ValueError(f"{tool.name}: scope rules need a discovery section")
        return self
