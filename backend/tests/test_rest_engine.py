"""REST engine unit tests with mocked HTTP: presets (GitHub, Jira, Custom REST), scope
enforcement, read-only rules, SSRF, secrets and response limits. No network, no database."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

import app.connectors.guards.http as http_guard
from app.connectors.catalog import catalog, presets
from app.connectors.engines.rest.engine import RestEngine
from app.connectors.engines.rest.models import RestConfig, RestSecret
from app.connectors.guards.network import ResolvedTarget, resolve_target
from app.connectors.sdk import (
    ConnectorError,
    ExposedItem,
    ObjectInfo,
    Preset,
    SourceContext,
    ToolRejected,
)
from app.core.config import Settings
from tests.conftest import TEST_MASTER_KEY

ENGINE = RestEngine()
GH_TOKEN = "github_pat_SECRET_token_1234567890"
JIRA_TOKEN = "ATATT-secret-jira-token-123"
JIRA_URL = "https://acme.atlassian.net"

# Hostnames used in tests and the (public or internal) addresses they "resolve" to.
FAKE_DNS = {
    "api.github.com": "140.82.112.6",
    "acme.atlassian.net": "104.192.142.1",
    "api.example.com": "93.184.216.34",
    "specs.example.com": "93.184.216.35",
    "internal.example.com": "10.0.0.5",
}


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "env": "test",
        "database_url": "postgresql+asyncpg://unused/unused",
        "jwt_secret": "test-secret-" + "x" * 40,
        "master_key": TEST_MASTER_KEY,
        "connector_allow_private_hosts": False,
        **overrides,
    }
    return Settings(**values)


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve test hostnames without DNS; the real address checks still run."""

    async def resolve(host: str, port: int, **kw: Any) -> ResolvedTarget:
        ip = FAKE_DNS.get(host.lower())
        if ip is None:
            return await resolve_target(host, port, **kw)  # IP literals: real checks
        target = await resolve_target(ip, port, **kw)  # raises for private/metadata IPs
        return ResolvedTarget(host=host, port=port, addresses=target.addresses)

    monkeypatch.setattr(http_guard, "resolve_target", resolve)


@dataclass
class Api:
    """A tiny mock API: routes are (method, path) -> handler(request) -> Response."""

    routes: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]] = field(
        default_factory=dict
    )
    calls: list[httpx.Request] = field(default_factory=list)

    def add(self, method: str, path: str, handler: Any) -> None:
        if not callable(handler):
            body = handler
            handler = lambda _req: httpx.Response(200, json=body)  # noqa: E731
        self.routes[(method, path)] = handler

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        route = self.routes.get((request.method, request.url.path))
        if route is None:
            return httpx.Response(404, json={"message": "Not Found"})
        return route(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


def ctx_for(
    preset_id: str,
    api: Api,
    *,
    config: dict[str, Any] | None = None,
    secret: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> SourceContext:
    preset = presets()[preset_id]
    user = {k: v for k, v in (config or {}).items() if k not in preset.hidden_fields}
    return SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=RestConfig.model_validate({**preset.defaults, **user}),
        secret=RestSecret.model_validate(secret or {}),
        settings=settings or make_settings(),
        preset=preset,
        extras={"http_transport": api.transport},
    )


def exposed_from(objects: list[ObjectInfo], paths: list[str]) -> list[ExposedItem]:
    by_path = {o.path: o for o in objects}
    return [
        ExposedItem(
            path=p,
            kind=by_path[p].kind,
            name=by_path[p].name,
            description=by_path[p].description,
            synonyms=(),
            columns=(),
            row_estimate=None,
            meta=by_path[p].meta,
        )
        for p in paths
    ]


def stage_map(report: Any) -> dict[str, str]:
    return {s.key: s.status for s in report.stages}


# ---------------------------------------------------------------- GitHub fixtures


def gh_repo(full_name: str) -> dict[str, Any]:
    return {"full_name": full_name, "name": full_name.split("/")[1], "description": "repo"}


def gh_pull(number: int) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"PR {number}",
        "state": "open",
        "draft": False,
        "user": {"login": "octocat"},
        "head": {"ref": f"feature-{number}"},
        "base": {"ref": "main"},
        "created_at": "2026-11-01T10:00:00Z",
        "updated_at": "2026-11-02T10:00:00Z",
        "closed_at": None,
        "merged_at": None,
        "html_url": f"https://github.com/acme/api/pull/{number}",
    }


def github_api(repos: list[str] | None = None, scopes: str | None = None) -> Api:
    api = Api()
    repos = repos if repos is not None else ["acme/api", "acme/web"]
    headers = {"X-OAuth-Scopes": scopes} if scopes is not None else {}
    api.add("GET", "/user", lambda _r: httpx.Response(200, json={"login": "bot"}, headers=headers))

    def user_repos(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params.get("page", "1"))
        size = int(req.url.params["per_page"])
        chunk = repos[(page - 1) * size : page * size]
        return httpx.Response(200, json=[gh_repo(r) for r in chunk])

    api.add("GET", "/user/repos", user_repos)
    api.add("GET", "/repos/acme/api/pulls", [gh_pull(1), gh_pull(2)])
    return api


async def github_setup(api: Api, expose: list[str]) -> tuple[SourceContext, list[ExposedItem]]:
    ctx = ctx_for("github", api, secret={"token": GH_TOKEN})
    snapshot = await ENGINE.discover(ctx)
    return ctx, exposed_from(snapshot.objects, expose)


# ---------------------------------------------------------------- catalog & presets


def test_presets_in_catalog() -> None:
    entries = {e.id: e for e in catalog()}
    for pid in ("jira", "github", "custom-rest"):
        assert entries[pid].status == "available" and entries[pid].engine == "rest"
    gh = entries["github"]
    assert gh.config_schema is not None and gh.config_schema["properties"] == {}
    assert gh.secret_schema is not None
    assert list(gh.secret_schema["properties"]) == ["token"]
    assert "read-only" in gh.secret_schema["properties"]["token"]["title"]
    jira = entries["jira"]
    assert jira.secret_schema is not None and jira.config_schema is not None
    assert jira.secret_schema["properties"]["username"]["title"] == "Account email"
    assert jira.secret_schema["properties"]["password"]["title"] == "API token"
    assert list(jira.config_schema["properties"]) == ["base_url"]
    custom = entries["custom-rest"]
    assert custom.config_schema is not None
    assert {"openapi_url", "openapi_spec", "endpoints"} <= set(custom.config_schema["properties"])


def _preset(spec: dict[str, Any], **kw: Any) -> Preset:
    return Preset.model_validate(
        {"id": "t1", "name": "T", "category": "saas", "engine": "rest", "spec": spec, **kw}
    )


GOOD_TOOL = {
    "name": "list_things",
    "request": {"path": "/things/{id}"},
    "params": {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
        "additionalProperties": False,
    },
}


@pytest.mark.parametrize(
    "spec",
    [
        {"tools": [{**GOOD_TOOL, "request": {"method": "PUT", "path": "/things/{id}"}}]},
        {"tools": [{**GOOD_TOOL, "request": {"method": "DELETE", "path": "/things/{id}"}}]},
        {"tools": [{**GOOD_TOOL, "request": {"path": "/things/{other}"}}]},
        {"tools": [{**GOOD_TOOL, "request": {"path": "/a/../b"}}]},
        {"tools": [{**GOOD_TOOL, "name": "Bad Name"}]},
        {"tools": [{**GOOD_TOOL, "params": {"type": "object", "properties": {"id": {}}}}]},
        {"tools": [GOOD_TOOL], "headers": {"Authorization": "x"}},
        {"tools": [GOOD_TOOL], "bogus": 1},
        # Presets with scope objects need a scope rule on every tool.
        {
            "test": {"request": {"path": "/me"}},
            "discovery": {
                "request": {"path": "/projects"},
                "id_field": "key",
                "id_pattern": "^[A-Z]+$",
            },
            "tools": [GOOD_TOOL],
        },
    ],
)
def test_bad_preset_specs_rejected(spec: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ENGINE.check_preset(_preset(spec, hidden_fields=["base_url"]))


def test_tools_need_fixed_base_url() -> None:
    with pytest.raises(ValueError):
        ENGINE.check_preset(_preset({"tools": [GOOD_TOOL]}))
    ENGINE.check_preset(_preset({"tools": [GOOD_TOOL]}, hidden_fields=["base_url"]))


@pytest.mark.parametrize(
    "config",
    [
        {"base_url": "https://user:pw@api.example.com"},
        {"base_url": "ftp://api.example.com"},
        {"base_url": "https://api.example.com/?x=1"},
        {"base_url": "https://api.example.com", "headers": {"Host": "evil.com"}},
        {"base_url": "https://api.example.com", "headers": {"Authorization": "Bearer x"}},
        {"base_url": "https://api.example.com", "headers": {"Cookie": "a=b"}},
        {"base_url": "https://api.example.com", "headers": {"X-Ok": "a\r\nInjected: 1"}},
        {"base_url": "https://api.example.com", "auth_type": "api_key_header"},
        {
            "base_url": "https://api.example.com",
            "auth_type": "api_key_header",
            "api_key_name": "Content-Length",
        },
        {
            "base_url": "https://api.example.com",
            "endpoints": [{"name": "x", "method": "DELETE", "path": "/x"}],
        },
        {
            "base_url": "https://api.example.com",
            "endpoints": [{"name": "x", "method": "PUT", "path": "/x"}],
        },
    ],
)
def test_invalid_configs(config: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RestConfig.model_validate(config)


# ---------------------------------------------------------------- GitHub


async def test_github_test_connection_and_discovery() -> None:
    repos = [f"acme/repo{i}" for i in range(100)] + ["acme/api", "acme/web"]
    api = github_api(repos)
    ctx = ctx_for("github", api, secret={"token": GH_TOKEN})
    report = await ENGINE.test_connection(ctx)
    assert stage_map(report) == {
        "url": "passed",
        "network": "passed",
        "auth": "passed",
        "privileges": "passed",
        "objects": "passed",
    }
    first = api.calls[0]
    assert first.headers["Authorization"] == f"Bearer {GH_TOKEN}"
    # text-match variant so code search returns snippets; harmless for other endpoints.
    assert first.headers["Accept"] == "application/vnd.github.text-match+json"
    assert first.headers["X-GitHub-Api-Version"] == "2026-03-10"
    assert first.headers["Host"] == "api.github.com"

    snapshot = await ENGINE.discover(ctx)
    objs = snapshot.by_path()
    assert len([o for o in snapshot.objects if o.kind == "project"]) == 102  # two pages
    assert objs["acme/api"].kind == "project"
    ops = {o.path for o in snapshot.objects if o.kind == "operation"}
    assert ops == {
        "list_repo_files",
        "search_code",
        "get_file",
        "search_issues_and_prs",
        "get_issue",
        "list_pull_requests",
        "get_pull_request",
        "list_commits",
        "list_workflow_runs",
    }
    assert not any(o.requires_confirmation for o in snapshot.objects)
    assert objs["list_pull_requests"].meta["request"]["method"] == "GET"
    # Deterministic meta -> stable fingerprints.
    again = await ENGINE.discover(ctx)
    assert (
        again.by_path()["list_pull_requests"].fingerprint()
        == objs["list_pull_requests"].fingerprint()
    )


async def test_github_classic_token_with_write_scopes_warns() -> None:
    api = github_api(scopes="repo, read:org, user:email")
    report = await ENGINE.test_connection(ctx_for("github", api, secret={"token": GH_TOKEN}))
    privileges = next(s for s in report.stages if s.key == "privileges")
    assert privileges.status == "warning" and "repo" in (privileges.detail or "")
    assert "user:email" not in (privileges.detail or "") and report.ok

    api = github_api(scopes="read:org, read:user")
    report = await ENGINE.test_connection(ctx_for("github", api, secret={"token": GH_TOKEN}))
    assert stage_map(report)["privileges"] == "passed"


async def test_github_bad_token() -> None:
    api = github_api()
    api.add("GET", "/user", lambda _r: httpx.Response(401, json={"message": "Bad credentials"}))
    report = await ENGINE.test_connection(ctx_for("github", api, secret={"token": GH_TOKEN}))
    assert stage_map(report)["auth"] == "failed" and stage_map(report)["objects"] == "skipped"
    assert GH_TOKEN not in report.model_dump_json()


async def test_github_missing_token() -> None:
    report = await ENGINE.test_connection(ctx_for("github", github_api()))
    assert stage_map(report)["auth"] == "failed"  # nothing sent without credentials
    assert "Credentials are missing" in (report.first_failure.detail or "")  # type: ignore[union-attr]


async def test_github_tools_scoped_to_exposed_repos() -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api", "list_pull_requests", "get_issue"])
    tools = {t.action: t for t in ENGINE.build_tools(ctx, exposed)}
    assert set(tools) == {"list_pull_requests", "get_issue"}
    params = tools["list_pull_requests"].parameters
    assert params["properties"]["repo"]["enum"] == ["acme/api"]
    assert params["additionalProperties"] is False and "max_results" in params["properties"]

    # No repos exposed -> repo-scoped tools aren't offered at all.
    _, only_ops = await github_setup(api, ["list_pull_requests"])
    assert ENGINE.build_tools(ctx, only_ops) == []


async def test_github_repos_only_enables_curated_read_operations() -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api"])
    tools = {t.action: t for t in ENGINE.build_tools(ctx, exposed)}
    assert {"list_pull_requests", "search_issues_and_prs", "get_issue"} <= set(tools)
    assert tools["list_pull_requests"].parameters["properties"]["repo"]["enum"] == ["acme/api"]
    assert "Operations:" in ENGINE.digest(ctx, exposed)


async def test_github_list_pull_requests_fixture() -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api", "list_pull_requests"])
    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "list_pull_requests", {"repo": "acme/api"}, exposed, max_rows=100
    )
    req = api.calls[0]
    assert req.url.path == "/repos/acme/api/pulls"
    assert dict(req.url.params) == {"state": "open", "per_page": "100", "page": "1"}
    assert req.headers["Authorization"] == f"Bearer {GH_TOKEN}"
    assert run.display_query == "GET /repos/acme/api/pulls?state=open"
    result = run.result
    names = [c.name for c in result.columns]
    assert names[:4] == ["number", "title", "state", "draft"]
    assert result.rows[0][:6] == [1, "PR 1", "open", False, "octocat", "feature-1"]
    assert len(result.rows) == 2 and result.truncated is False
    assert result.columns[0].type == "integer"


async def test_github_code_tools_tree_search_and_file() -> None:
    import base64

    api = github_api()
    api.add(
        "GET",
        "/repos/acme/api/git/trees/HEAD",
        {
            "tree": [
                {"path": "app/core/config.py", "type": "blob", "size": 120},
                {"path": "app", "type": "tree"},
            ]
        },
    )
    api.add(
        "GET",
        "/search/code",
        {
            "items": [
                {
                    "path": "app/core/config.py",
                    "html_url": "https://github.com/acme/api/blob/main/app/core/config.py",
                    "repository": {"full_name": "acme/api"},
                    "text_matches": [{"fragment": "class Settings(BaseSettings):"}],
                },
                # A result from a repo that isn't exposed must be dropped.
                {"path": "leak.py", "repository": {"full_name": "evil/other"}},
            ]
        },
    )
    source = b"from pydantic import BaseModel\n\nclass Settings(BaseSettings):\n    debug: bool = False\n"
    api.add(
        "GET",
        "/repos/acme/api/contents/app/core/config.py",
        {
            "path": "app/core/config.py",
            "type": "file",
            "size": len(source),
            "content": base64.b64encode(source).decode(),
            "html_url": "u",
        },
    )
    ctx, exposed = await github_setup(api, ["acme/api"])  # repo only: curated GET tools on

    api.calls.clear()
    tree = await ENGINE.call_tool(
        ctx, "list_repo_files", {"repo": "acme/api"}, exposed, max_rows=100
    )
    assert api.calls[0].url.path == "/repos/acme/api/git/trees/HEAD"
    assert api.calls[0].url.params["recursive"] == "1"
    assert tree.result.rows[0][:2] == ["app/core/config.py", "blob"]

    api.calls.clear()
    found = await ENGINE.call_tool(
        ctx, "search_code", {"q": "Settings language:python"}, exposed, max_rows=100
    )
    assert api.calls[0].url.params["q"] == "Settings language:python repo:acme/api"
    assert [r[0] for r in found.result.rows] == ["app/core/config.py"]
    assert found.result.rows[0][2] == "class Settings(BaseSettings):"

    api.calls.clear()
    read = await ENGINE.call_tool(
        ctx,
        "get_file",
        {"repo": "acme/api", "file_path": "app/core/config.py"},
        exposed,
        max_rows=100,
    )
    assert api.calls[0].url.path == "/repos/acme/api/contents/app/core/config.py"
    content = read.result.rows[0][3]
    assert "3| class Settings(BaseSettings):" in content
    assert content.startswith("1| from pydantic")


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"q": "secret repo:evil/other"}, "scope"),
        ({"q": "token org:evil"}, "scope"),
        ({"q": "a OR b"}, "search_rejected"),
        ({"q": "Settings", "repo": "evil/other"}, "scope"),
    ],
)
async def test_github_code_search_stays_in_exposed_repos(args: dict[str, Any], code: str) -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api"])
    api.calls.clear()
    with pytest.raises(ToolRejected) as err:
        await ENGINE.call_tool(ctx, "search_code", args, exposed, max_rows=100)
    assert err.value.code == code
    assert api.calls == []


@pytest.mark.parametrize("file_path", ["../../etc/passwd", "app/../../x", "a//b", "a\\b", "/"])
async def test_github_get_file_rejects_path_tricks(file_path: str) -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api"])
    api.calls.clear()
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(
            ctx, "get_file", {"repo": "acme/api", "file_path": file_path}, exposed, max_rows=100
        )
    assert api.calls == []


async def test_github_pagination_and_row_cap() -> None:
    api = github_api()

    def pulls(req: httpx.Request) -> httpx.Response:
        page, size = int(req.url.params["page"]), int(req.url.params["per_page"])
        start = (page - 1) * size
        return httpx.Response(200, json=[gh_pull(n) for n in range(start, min(start + size, 250))])

    api.add("GET", "/repos/acme/api/pulls", pulls)
    ctx, exposed = await github_setup(api, ["acme/api", "list_pull_requests"])
    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "list_pull_requests", {"repo": "acme/api", "state": "all"}, exposed, max_rows=150
    )
    assert len(run.result.rows) == 150 and run.result.truncated is True
    assert [c.url.params["page"] for c in api.calls] == ["1", "2"]

    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "list_pull_requests", {"repo": "acme/api", "max_results": 5}, exposed, max_rows=150
    )
    assert len(run.result.rows) == 5 and api.calls[0].url.params["per_page"] == "5"
    assert len(api.calls) == 1


async def test_github_unexposed_repo_rejected() -> None:
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api", "list_pull_requests", "get_issue"])
    api.calls.clear()
    for repo in ("acme/web", "other/secret", "acme/api/../web", "../../user"):
        with pytest.raises(ToolRejected):
            await ENGINE.call_tool(ctx, "list_pull_requests", {"repo": repo}, exposed, max_rows=10)
    # Operations that aren't exposed can't be called either.
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, "list_commits", {"repo": "acme/api"}, exposed, max_rows=10)
    # Extra params (e.g. a header or URL) are refused by the schema.
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(
            ctx,
            "list_pull_requests",
            {"repo": "acme/api", "url": "https://evil.example"},
            exposed,
            max_rows=10,
        )
    assert api.calls == []


async def test_github_scope_check_without_enum(monkeypatch: pytest.MonkeyPatch) -> None:
    """With too many repos for an enum, the scope is still enforced in code."""
    import app.connectors.engines.rest.engine as engine_mod

    monkeypatch.setattr(engine_mod, "MAX_ENUM", 1)
    api = github_api()
    ctx, exposed = await github_setup(api, ["acme/api", "acme/web", "list_pull_requests"])
    spec = ENGINE.build_tools(ctx, exposed)[0]
    assert "enum" not in spec.parameters["properties"]["repo"]
    api.calls.clear()
    with pytest.raises(ToolRejected) as exc:
        await ENGINE.call_tool(
            ctx, "list_pull_requests", {"repo": "other/repo"}, exposed, max_rows=10
        )
    assert exc.value.code == "scope" and api.calls == []
    run = await ENGINE.call_tool(
        ctx, "list_pull_requests", {"repo": "ACME/API"}, exposed, max_rows=10
    )
    assert api.calls[0].url.path == "/repos/acme/api/pulls" and run.result.rows


def search_api() -> Api:
    api = github_api()

    def search(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "total_count": 2,
                "items": [
                    {
                        "number": 7,
                        "title": "Bug",
                        "state": "open",
                        "user": {"login": "a"},
                        "repository_url": "https://api.github.com/repos/acme/api",
                        "html_url": "https://github.com/acme/api/issues/7",
                    },
                    {
                        "number": 9,
                        "title": "Leaked",
                        "state": "open",
                        "user": {"login": "b"},
                        "repository_url": "https://api.github.com/repos/other/secret",
                        "html_url": "https://github.com/other/secret/issues/9",
                    },
                ],
            },
        )

    api.add("GET", "/search/issues", search)
    return api


async def test_github_search_injects_repo_qualifiers() -> None:
    api = search_api()
    ctx, exposed = await github_setup(api, ["acme/api", "acme/web", "search_issues_and_prs"])
    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "search_issues_and_prs", {"q": "is:issue label:bug"}, exposed, max_rows=50
    )
    q = api.calls[0].url.params["q"]
    assert q == "is:issue label:bug repo:acme/api repo:acme/web"
    # Results from other repositories are dropped even if the API returned them.
    assert [r[1] for r in run.result.rows] == [7]

    api.calls.clear()
    await ENGINE.call_tool(
        ctx,
        "search_issues_and_prs",
        {"q": "is:pr is:open", "repo": "acme/web"},
        exposed,
        max_rows=50,
    )
    assert api.calls[0].url.params["q"] == "is:pr is:open repo:acme/web"


@pytest.mark.parametrize(
    "query",
    [
        "is:issue repo:other/secret",
        "is:issue  REPO:other/secret",
        "is:issue -repo:acme/api",
        "is:issue org:other",
        "is:issue user:someone",
        "is:issue owner:someone",
        "is:issue bug OR is:pr",
        "is:issue (bug)",
        "is:issue NOT bug",
        "label:bug",  # missing is:issue / is:pr
        "is:issue\nrepo:x/y",
    ],
)
async def test_github_search_escape_attempts_rejected(query: str) -> None:
    api = search_api()
    ctx, exposed = await github_setup(api, ["acme/api", "search_issues_and_prs"])
    api.calls.clear()
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, "search_issues_and_prs", {"q": query}, exposed, max_rows=10)
    assert api.calls == []


async def test_github_get_issue_single_object() -> None:
    api = github_api()
    api.add(
        "GET",
        "/repos/acme/api/issues/42",
        {"number": 42, "title": "Crash", "state": "closed", "user": {"login": "x"}, "body": "b"},
    )
    ctx, exposed = await github_setup(api, ["acme/api", "get_issue"])
    tool = ENGINE.build_tools(ctx, exposed)[0]
    assert "max_results" not in tool.parameters["properties"]
    run = await ENGINE.call_tool(
        ctx, "get_issue", {"repo": "acme/api", "issue_number": 42}, exposed, max_rows=10
    )
    assert run.display_query == "GET /repos/acme/api/issues/42"
    assert run.result.rows[0][:3] == [42, "Crash", "closed"]


# ---------------------------------------------------------------- Jira


def jira_issue(key: str, summary: str = "Thing") -> dict[str, Any]:
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Bug"},
            "priority": {"name": "High"},
            "assignee": {"displayName": "Ada"},
            "reporter": None,
            "created": "2026-11-01T10:00:00.000+0000",
            "labels": ["backend", "p1"],
            "project": {"key": key.split("-")[0]},
        },
    }


def jira_api() -> Api:
    api = Api()
    api.add("GET", "/rest/api/3/myself", {"accountId": "1", "displayName": "Bot"})

    def projects(req: httpx.Request) -> httpx.Response:
        start = int(req.url.params["startAt"])
        all_projects = [
            {"key": "ABC", "name": "Alpha", "description": "Main"},
            {"key": "OPS", "name": "Ops"},
            {"key": "SEC", "name": "Security"},
        ]
        chunk = all_projects[start : start + 2]
        return httpx.Response(200, json={"values": chunk, "isLast": start + 2 >= len(all_projects)})

    api.add("GET", "/rest/api/3/project/search", projects)

    def search(req: httpx.Request) -> httpx.Response:
        token = req.url.params.get("nextPageToken")
        if token is None:
            return httpx.Response(
                200,
                json={
                    "issues": [jira_issue("ABC-1"), jira_issue("SEC-9", "secret")],
                    "nextPageToken": "t2",
                },
            )
        return httpx.Response(200, json={"issues": [jira_issue("OPS-2")], "isLast": True})

    api.add("GET", "/rest/api/3/search/jql", search)
    api.add("GET", "/rest/api/3/issue/ABC-1", jira_issue("ABC-1"))
    return api


def jira_ctx(api: Api, **kw: Any) -> SourceContext:
    config = {"base_url": JIRA_URL, **kw.pop("config", {})}
    return ctx_for(
        "jira",
        api,
        config=config,
        secret={"username": "bot@acme.com", "password": JIRA_TOKEN},
        **kw,
    )


async def jira_setup(api: Api, expose: list[str]) -> tuple[SourceContext, list[ExposedItem]]:
    ctx = jira_ctx(api)
    snapshot = await ENGINE.discover(ctx)
    return ctx, exposed_from(snapshot.objects, expose)


async def test_jira_test_and_discovery() -> None:
    api = jira_api()
    ctx = jira_ctx(api)
    report = await ENGINE.test_connection(ctx)
    assert report.ok and stage_map(report)["objects"] == "passed"
    assert api.calls[0].url.path == "/rest/api/3/myself"
    assert api.calls[0].headers["Authorization"].startswith("Basic ")
    assert api.calls[0].headers["Host"] == "acme.atlassian.net"

    snapshot = await ENGINE.discover(ctx)
    projects = [o for o in snapshot.objects if o.kind == "project"]
    assert [p.path for p in projects] == ["ABC", "OPS", "SEC"]  # offset pagination + isLast
    assert projects[0].name == "Alpha" and projects[0].description == "Main"
    assert {o.path for o in snapshot.objects if o.kind == "operation"} == {
        "search_issues",
        "get_issue",
    }


async def test_jira_base_url_must_be_atlassian_site() -> None:
    api = jira_api()
    report = await ENGINE.test_connection(
        jira_ctx(api, config={"base_url": "https://api.example.com"})
    )
    assert stage_map(report)["url"] == "failed" and api.calls == []


async def test_jira_search_restricted_to_exposed_projects() -> None:
    api = jira_api()
    ctx, exposed = await jira_setup(api, ["ABC", "OPS", "search_issues"])
    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx,
        "search_issues",
        {"jql": 'status = "In Progress" order by updated DESC'},
        exposed,
        max_rows=100,
    )
    jql = api.calls[0].url.params["jql"]
    assert jql == 'project in ("ABC", "OPS") AND (status = "In Progress") order by updated DESC'
    assert api.calls[1].url.params["nextPageToken"] == "t2"  # token pagination
    # SEC-9 came back from the (mock) API but SEC isn't exposed: dropped.
    assert [r[0] for r in run.result.rows] == ["ABC-1", "OPS-2"]
    row = run.result.rows[0]
    assert row[1:5] == ["Thing", "In Progress", "Bug", "High"]
    assert row[11] == "backend, p1"
    assert run.display_query.startswith("GET /rest/api/3/search/jql?jql=project in")

    # Default JQL: everything in scope, newest first.
    api.calls.clear()
    await ENGINE.call_tool(ctx, "search_issues", {}, exposed, max_rows=1)
    assert api.calls[0].url.params["jql"] == 'project in ("ABC", "OPS") ORDER BY updated DESC'
    assert api.calls[0].url.params["maxResults"] == "1"


@pytest.mark.parametrize(
    "jql",
    [
        "status = Done) OR (project = SEC",
        "status = Done)) OR ((project = SEC",
        'summary ~ "unterminated',
        "(status = Done",
        "status = Done ORDER BY created) OR (project = SEC",
        "status = Done ORDER BY created OR project = SEC",
    ],
)
async def test_jira_jql_escape_attempts_rejected(jql: str) -> None:
    api = jira_api()
    ctx, exposed = await jira_setup(api, ["ABC", "search_issues"])
    api.calls.clear()
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, "search_issues", {"jql": jql}, exposed, max_rows=10)
    assert api.calls == []


async def test_jira_jql_with_or_stays_inside_scope() -> None:
    api = jira_api()
    ctx, exposed = await jira_setup(api, ["ABC", "search_issues"])
    api.calls.clear()
    await ENGINE.call_tool(
        ctx,
        "search_issues",
        {"jql": 'project = SEC OR summary ~ ")"'},
        exposed,
        max_rows=10,
    )
    jql = api.calls[0].url.params["jql"]
    assert jql == 'project in ("ABC") AND (project = SEC OR summary ~ ")")'


async def test_jira_get_issue_scope() -> None:
    api = jira_api()
    ctx, exposed = await jira_setup(api, ["ABC", "get_issue"])
    run = await ENGINE.call_tool(ctx, "get_issue", {"issue_key": "ABC-1"}, exposed, max_rows=10)
    assert run.result.rows[0][0] == "ABC-1"
    api.calls.clear()
    for key in ("SEC-9", "ABC-1/../SEC-9", "abc-1"):
        with pytest.raises(ToolRejected):
            await ENGINE.call_tool(ctx, "get_issue", {"issue_key": key}, exposed, max_rows=10)
    assert api.calls == []


async def test_jira_secrets_not_in_errors() -> None:
    api = jira_api()
    api.add(
        "GET",
        "/rest/api/3/search/jql",
        lambda _r: httpx.Response(500, json={"message": f"boom for {JIRA_TOKEN}"}),
    )
    ctx, exposed = await jira_setup(api, ["ABC", "search_issues"])
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "search_issues", {"jql": "x = 1"}, exposed, max_rows=10)
    assert JIRA_TOKEN not in str(exc.value) and "HTTP 500" in str(exc.value)
    assert "****" in str(exc.value)


# ---------------------------------------------------------------- Custom REST / OpenAPI

OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Shop", "version": "1"},
    "paths": {
        "/orders": {
            "get": {
                "operationId": "listOrders",
                "summary": "List orders",
                "parameters": [
                    {"$ref": "#/components/parameters/Status"},
                    {"name": "page[size]", "in": "query", "schema": {"type": "integer"}},
                    {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                ],
            },
            "post": {
                "operationId": "createOrder",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Order"}}
                    },
                },
            },
        },
        "/orders/{order-id}": {
            "parameters": [
                {"name": "order-id", "in": "path", "required": True, "schema": {"type": "string"}}
            ],
            "get": {"summary": "Get one order", "description": "By id."},
            "put": {"operationId": "replaceOrder"},
            "patch": {"operationId": "updateOrder"},
            "delete": {"operationId": "deleteOrder"},
        },
        "/secure": {
            "get": {
                "operationId": "needsHeader",
                "parameters": [
                    {
                        "name": "X-Key",
                        "in": "header",
                        "required": True,
                        "schema": {"type": "string"},
                    }
                ],
            }
        },
        "/loop": {
            "get": {
                "operationId": "loop",
                "parameters": [{"$ref": "#/components/parameters/Loop"}],
            }
        },
    },
    "components": {
        "parameters": {
            "Status": {
                "name": "status",
                "in": "query",
                "schema": {"type": "string", "enum": ["open", "shipped"]},
            },
            "Loop": {"$ref": "#/components/parameters/Loop"},
        },
        "schemas": {
            "Order": {
                "type": "object",
                "properties": {
                    "note": {"type": "string"},
                    "child": {"$ref": "#/components/schemas/Order"},
                },
            }
        },
    },
}


def custom_ctx(api: Api, **config: Any) -> SourceContext:
    secret = config.pop("secret", {"token": "custom-secret-token"})
    settings = config.pop("settings", None)
    return ctx_for(
        "custom-rest",
        api,
        config={"base_url": "https://api.example.com/v1", **config},
        secret=secret,
        settings=settings,
    )


async def test_openapi_import() -> None:
    api = Api()
    ctx = custom_ctx(api, openapi_spec=json.dumps(OPENAPI))
    snapshot = await ENGINE.discover(ctx)
    ops = snapshot.by_path()
    assert set(ops) == {"list_orders", "create_order", "get_orders_order_id"}
    # Writes are never offered; header-only and circular operations are skipped.
    assert not {"replace_order", "update_order", "delete_order", "needs_header", "loop"} & set(ops)
    listing = ops["list_orders"]
    assert listing.requires_confirmation is False and listing.description == "List orders"
    props = listing.meta["params"]["properties"]
    assert props["status"] == {"type": "string", "enum": ["open", "shipped"]}
    assert "page_size" in props and "X_Trace" not in props
    assert listing.meta["request"]["query"] == {"status": "{status}", "page[size]": "{page_size}"}
    one = ops["get_orders_order_id"]
    assert one.meta["request"]["path"] == "/orders/{order_id}"
    assert one.meta["params"]["required"] == ["order_id"]
    assert one.description == "Get one order. By id."
    create = ops["create_order"]
    assert create.requires_confirmation is True and create.meta["request"]["method"] == "POST"


async def test_openapi_yaml_and_bad_documents() -> None:
    api = Api()
    yaml_doc = "openapi: 3.1.0\npaths:\n  /ping:\n    get:\n      operationId: ping\n"
    snapshot = await ENGINE.discover(custom_ctx(api, openapi_spec=yaml_doc))
    assert [o.path for o in snapshot.objects] == ["ping"]

    bombs = [
        "openapi: 3.0.0\na: &a [x, x]\nb: &b [*a, *a]\npaths: {}\n",  # YAML aliases
        '{"swagger": "2.0", "paths": {}}',
        "just text",
        '{"openapi": "3.0.0"}',
    ]
    for text in bombs:
        with pytest.raises(ConnectorError):
            await ENGINE.discover(custom_ctx(api, openapi_spec=text))


async def test_openapi_url_fetched_through_guard() -> None:
    api = Api()
    api.add("GET", "/openapi.json", OPENAPI)
    snapshot = await ENGINE.discover(
        custom_ctx(api, openapi_url="https://specs.example.com/openapi.json")
    )
    assert "list_orders" in snapshot.by_path()
    assert api.calls[0].headers["Host"] == "specs.example.com"
    assert "Authorization" not in api.calls[0].headers  # the API token isn't sent to spec hosts

    for url in (
        "https://169.254.169.254/latest/meta-data",
        "https://internal.example.com/openapi.json",
        "https://127.0.0.1/openapi.json",
    ):
        with pytest.raises(ConnectorError) as exc:
            await ENGINE.discover(custom_ctx(api, openapi_url=url))
        assert "Blocked" in str(exc.value)


async def test_custom_rest_get_and_post_operations() -> None:
    api = Api()
    api.add(
        "GET",
        "/v1/orders",
        {"data": [{"id": 1, "total": 9.5, "customer": {"name": "Ada"}, "tags": ["a", "b"]}]},
    )
    seen: list[Any] = []

    def search(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=[{"id": 2}])

    api.add("POST", "/v1/orders", search)
    ctx = custom_ctx(api, openapi_spec=json.dumps(OPENAPI))
    snapshot = await ENGINE.discover(ctx)
    exposed = exposed_from(snapshot.objects, ["list_orders", "create_order"])
    run = await ENGINE.call_tool(ctx, "list_orders", {"status": "open"}, exposed, max_rows=10)
    assert api.calls[-1].url.path == "/v1/orders"
    assert api.calls[-1].headers["Authorization"] == "Bearer custom-secret-token"
    assert [c.name for c in run.result.columns] == ["id", "total", "customer.name", "tags"]
    assert run.result.rows == [[1, 9.5, "Ada", "a, b"]]
    assert run.display_query == "GET /orders?status=open"

    # POST operations are only offered once the admin confirmed them (the chat layer
    # filters unconfirmed ones out; the engine sends the validated JSON body).
    run = await ENGINE.call_tool(ctx, "create_order", {"body": {"note": "x"}}, exposed, max_rows=10)
    assert seen == [{"note": "x"}] and run.display_query.startswith("POST /orders")


async def test_manual_endpoints_and_path_traversal() -> None:
    api = Api()
    api.add("GET", "/v1/items/abc", {"id": "abc"})
    endpoints = [
        {
            "name": "get_item",
            "path": "/items/{id}",
            "params": [{"name": "id", "location": "path"}, {"name": "expand"}],
        }
    ]
    ctx = custom_ctx(api, endpoints=endpoints)
    snapshot = await ENGINE.discover(ctx)
    exposed = exposed_from(snapshot.objects, ["get_item"])
    run = await ENGINE.call_tool(ctx, "get_item", {"id": "abc"}, exposed, max_rows=10)
    assert run.result.rows == [["abc"]]
    api.calls.clear()
    for bad in ("..", ".", "", "a/b", "../admin", "a\\b", "x\ny"):
        with pytest.raises(ToolRejected):
            await ENGINE.call_tool(ctx, "get_item", {"id": bad}, exposed, max_rows=10)
    assert api.calls == []
    # Encoded traversal stays a single, literal segment.
    with pytest.raises(ConnectorError):  # 404 from the mock: no such item
        await ENGINE.call_tool(ctx, "get_item", {"id": "%2e%2e"}, exposed, max_rows=10)
    assert api.calls[0].url.raw_path == b"/v1/items/%252e%252e"


# ---------------------------------------------------------------- network & limits


@pytest.mark.parametrize(
    ("base_url", "allow_private"),
    [
        ("https://127.0.0.1", False),
        ("https://10.1.2.3", False),
        ("https://internal.example.com", False),
        ("https://169.254.169.254", True),  # metadata: blocked even in dev
        ("https://[::1]", False),
    ],
)
async def test_ssrf_blocked(base_url: str, allow_private: bool) -> None:
    api = Api()
    settings = make_settings(connector_allow_private_hosts=allow_private)
    ctx = custom_ctx(api, base_url=base_url, test_path="/me", settings=settings)
    report = await ENGINE.test_connection(ctx)
    assert stage_map(report)["url"] == "failed"
    assert "Blocked" in (report.first_failure.detail or "")  # type: ignore[union-attr]
    ctx = custom_ctx(
        api,
        base_url=base_url,
        endpoints=[{"name": "me", "path": "/me"}],
        settings=settings,
    )
    snapshot = await ENGINE.discover(ctx)
    with pytest.raises(ConnectorError):
        await ENGINE.call_tool(ctx, "me", {}, exposed_from(snapshot.objects, ["me"]), max_rows=10)
    assert api.calls == []


async def test_plain_http_refused() -> None:
    api = Api()
    report = await ENGINE.test_connection(custom_ctx(api, base_url="http://api.example.com"))
    assert stage_map(report)["url"] == "failed" and api.calls == []


async def test_redirect_not_followed() -> None:
    api = Api()
    api.add(
        "GET",
        "/v1/me",
        lambda _r: httpx.Response(302, headers={"Location": "https://169.254.169.254/"}),
    )
    report = await ENGINE.test_connection(custom_ctx(api, test_path="/me"))
    assert stage_map(report)["network"] == "failed"
    assert "redirect" in (report.first_failure.detail or "")  # type: ignore[union-attr]
    assert len(api.calls) == 1


async def test_response_size_cap() -> None:
    api = Api()
    api.add("GET", "/v1/big", [{"x": "y" * 500} for _ in range(10)])
    ctx = custom_ctx(
        api,
        endpoints=[{"name": "big", "path": "/big"}],
        settings=make_settings(http_max_response_bytes=1000),
    )
    snapshot = await ENGINE.discover(ctx)
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "big", {}, exposed_from(snapshot.objects, ["big"]), max_rows=10)
    assert "larger than" in str(exc.value)


async def test_retry_after_honoured_once() -> None:
    api = Api()
    attempts: list[int] = []

    def flaky(_req: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=[{"ok": True}])

    api.add("GET", "/v1/flaky", flaky)
    ctx = custom_ctx(api, endpoints=[{"name": "flaky", "path": "/flaky"}])
    exposed = exposed_from((await ENGINE.discover(ctx)).objects, ["flaky"])
    run = await ENGINE.call_tool(ctx, "flaky", {}, exposed, max_rows=10)
    assert run.result.rows == [[True]] and len(attempts) == 2

    # A long Retry-After isn't waited for; one attempt, then a clear error.
    api.add("GET", "/v1/flaky", lambda _r: httpx.Response(429, headers={"Retry-After": "120"}))
    api.calls.clear()
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "flaky", {}, exposed, max_rows=10)
    assert "rate limit" in str(exc.value) and len(api.calls) == 1


async def test_api_key_in_query_never_displayed() -> None:
    api = Api()
    api.add("GET", "/v1/items", [{"id": 1}])
    ctx = custom_ctx(
        api,
        auth_type="api_key_query",
        api_key_name="access",
        endpoints=[{"name": "items", "path": "/items", "params": [{"name": "q"}]}],
        secret={"api_key": "query-secret-key-123"},
    )
    exposed = exposed_from((await ENGINE.discover(ctx)).objects, ["items"])
    run = await ENGINE.call_tool(ctx, "items", {"q": "x"}, exposed, max_rows=10)
    assert api.calls[0].url.params["access"] == "query-secret-key-123"
    assert run.display_query == "GET /items?q=x"
    assert "query-secret-key-123" not in run.display_query


async def test_api_key_header_and_static_headers() -> None:
    api = Api()
    api.add("GET", "/v1/items", [{"id": 1}])
    ctx = custom_ctx(
        api,
        auth_type="api_key_header",
        api_key_name="X-API-Key",
        headers={"X-Tenant": "acme"},
        endpoints=[{"name": "items", "path": "/items"}],
        secret={"api_key": "header-secret-key"},
    )
    exposed = exposed_from((await ENGINE.discover(ctx)).objects, ["items"])
    await ENGINE.call_tool(ctx, "items", {}, exposed, max_rows=10)
    assert api.calls[0].headers["X-API-Key"] == "header-secret-key"
    assert api.calls[0].headers["X-Tenant"] == "acme"
    assert "Authorization" not in api.calls[0].headers


async def test_non_json_and_error_bodies_are_safe() -> None:
    api = Api()
    api.add("GET", "/v1/html", lambda _r: httpx.Response(200, text="<html>hi</html>"))
    api.add(
        "GET",
        "/v1/err",
        lambda _r: httpx.Response(400, text="bad request custom-secret-token " + "z" * 1000),
    )
    ctx = custom_ctx(
        api,
        endpoints=[{"name": "html", "path": "/html"}, {"name": "err", "path": "/err"}],
    )
    exposed = exposed_from((await ENGINE.discover(ctx)).objects, ["html", "err"])
    with pytest.raises(ConnectorError, match="didn't return JSON"):
        await ENGINE.call_tool(ctx, "html", {}, exposed, max_rows=10)
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "err", {}, exposed, max_rows=10)
    message = str(exc.value)
    assert "custom-secret-token" not in message and "HTTP 400" in message
    assert len(message) < 400


# ---------------------------------------------------------------- security review follow-ups

JQL_ESCAPES = [
    r"""summary ~ x\' ) OR project = SECRET OR ( summary ~ "a'b\"c" """,
    r'summary ~ x\" ) OR project = SEC OR ( summary ~ "a\"b"',
    r"summary ~ x\) OR project = SEC",
    r'summary ~ "abc\"',  # escape eats the closing quote
    r"summary ~ 'abc\'",
    'summary ~ "a" ) OR ( "b"',
    "summary ~ " + chr(0xFF02) + "x" + chr(0xFF02) + " ) OR (project = SEC",  # fullwidth
    "status = Done\u0000) OR (project = SEC",
]


@pytest.mark.parametrize("jql", JQL_ESCAPES)
def test_jql_escape_corpus(jql: str) -> None:
    from app.connectors.engines.rest.scope import restrict_jql

    with pytest.raises(ToolRejected):
        restrict_jql(jql, ["ABC"])


@pytest.mark.parametrize(
    ("jql", "inner"),
    [
        (r'summary ~ "say \"hi\" (x"', r'summary ~ "say \"hi\" (x"'),
        (r"summary ~ 'it\'s )'", r"summary ~ 'it\'s )'"),
        (r'text ~ "a\\"', r'text ~ "a\\"'),
    ],
)
def test_jql_escaped_quotes_inside_strings_allowed(jql: str, inner: str) -> None:
    from app.connectors.engines.rest.scope import restrict_jql

    assert restrict_jql(jql, ["ABC"]) == f'project in ("ABC") AND ({inner})'


GARBAGE_OPS: list[Any] = [
    {"parameters": {"not": "a list"}},
    {"parameters": [{"name": "x", "in": ["query"], "schema": {"type": "string"}}]},
    {"parameters": [{"name": "x", "in": {"q": 1}}]},
    {"parameters": [{"name": "x", "in": "query", "schema": {"type": "array", "maxItems": "9"}}]},
    {"parameters": [{"name": "x", "in": "query", "schema": {"type": "integer", "minimum": "a"}}]},
    {"parameters": [None, 3, "x"]},
    {"requestBody": {"content": "nope"}},
    {
        "requestBody": {
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": "x",
                        "properties": {"a": {"type": "string"}},
                    }
                }
            }
        }
    },
    {"requestBody": ["x"]},
    {"operationId": 12},
    {"summary": {"a": 1}},
]


async def test_malformed_openapi_never_crashes() -> None:
    paths: dict[str, Any] = {f"/g{i}": {"get": op, "post": op} for i, op in enumerate(GARBAGE_OPS)}
    paths["/weird"] = ["not", "a", "dict"]
    paths["/ok"] = {"get": {"operationId": "ok"}}
    doc = {"openapi": "3.0.0", "paths": paths}
    snapshot = await ENGINE.discover(custom_ctx(Api(), openapi_spec=json.dumps(doc)))
    assert "ok" in snapshot.by_path()
    for obj in snapshot.objects:  # whatever survived has a valid tool schema
        from app.connectors.guards.args import check_schema

        check_schema(obj.meta["params"])


async def test_redos_patterns_dropped_from_imported_schemas() -> None:
    patterns = ["(a+)+$", "(.*)*x", r"^(\w+\s?)*$", r"(a)\1", "a*b*c*d*", "x" * 201]
    params = [
        {"name": f"p{i}", "in": "query", "schema": {"type": "string", "pattern": pat}}
        for i, pat in enumerate(patterns)
    ]
    params.append(
        {"name": "safe", "in": "query", "schema": {"type": "string", "pattern": r"^[A-Z]{3}-\d+$"}}
    )
    doc = {"openapi": "3.0.0", "paths": {"/x": {"get": {"operationId": "x", "parameters": params}}}}
    snapshot = await ENGINE.discover(custom_ctx(Api(), openapi_spec=json.dumps(doc)))
    props = snapshot.by_path()["x"].meta["params"]["properties"]
    assert props["safe"]["pattern"] == r"^[A-Z]{3}-\d+$"
    assert all("pattern" not in props[f"p{i}"] for i in range(len(patterns)))
