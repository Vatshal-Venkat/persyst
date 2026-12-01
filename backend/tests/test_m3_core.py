"""Shared M3 plumbing: guarded HTTP, tool-argument validation, the agent's engine-tool path,
and preset spec/label handling."""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

import httpx
import pytest

from app.chat.agent import Agent
from app.chat.tools import ApiSourceTools, Toolset
from app.connectors.guards import http as guarded
from app.connectors.guards.args import check_schema, validate_args
from app.connectors.guards.network import ResolvedTarget
from app.connectors.results import QueryResult, ResultColumn
from app.connectors.sdk import (
    ConnectorError,
    EngineConfig,
    EngineSecret,
    ExposedItem,
    ObjectInfo,
    SchemaSnapshot,
    SourceContext,
    StageRecorder,
    ToolEngine,
    ToolRejected,
    ToolRun,
    ToolSpec,
)
from app.connectors.sdk import TestReport as Report
from app.core.config import Settings
from app.llm.base import Usage
from app.llm.scripted import Round, ScriptedProvider


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "env": "test",
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:1/x",
        "jwt_secret": "x" * 40,
        "master_key": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
        **overrides,
    }
    return Settings(**values)


# ---------------------------------------------------------------- guarded HTTP


class Recorder:
    def __init__(self, response: httpx.Response | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.response = response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.response or httpx.Response(200, json={"ok": True})


async def test_pins_ip_but_keeps_hostname_for_host_header_and_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, port: int, **_: Any) -> ResolvedTarget:
        assert (host, port) == ("api.example.com", 443)
        return ResolvedTarget(host=host, port=port, addresses=("203.0.113.20",))

    monkeypatch.setattr(guarded, "resolve_target", fake_resolve)
    rec = Recorder()
    async with guarded.guarded_client(make_settings(), inner=httpx.MockTransport(rec)) as client:
        resp = await client.get("https://api.example.com/v1/items?q=1")
    assert resp.status_code == 200
    sent = rec.requests[0]
    assert sent.url.host == "203.0.113.20"
    assert sent.url.path == "/v1/items"
    assert sent.headers["Host"] == "api.example.com"
    assert sent.extensions["sni_hostname"] == "api.example.com"
    assert "Persyst" in sent.headers["User-Agent"]


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/admin",
        "https://10.1.2.3/",
        "https://[::1]/",
        "https://2130706433/",
        "http://203.0.113.5/",  # plain http not allowed
        "ftp://203.0.113.5/",
        "file:///etc/passwd",
        "https://user:pw@203.0.113.5/",
    ],
)
async def test_blocked_urls(url: str) -> None:
    rec = Recorder()
    settings = make_settings(connector_allow_private_hosts=False)
    async with guarded.guarded_client(settings, inner=httpx.MockTransport(rec)) as client:
        with pytest.raises(guarded.UrlNotAllowed):
            await client.get(url)
    assert rec.requests == []


async def test_dev_allows_http_and_private_only_when_enabled() -> None:
    rec = Recorder()
    settings = make_settings(connector_allow_private_hosts=True, connector_allow_http=True)
    async with guarded.guarded_client(settings, inner=httpx.MockTransport(rec)) as client:
        await client.get("http://127.0.0.1:9000/x")
    assert rec.requests[0].url.port == 9000
    # Metadata stays blocked even in dev.
    async with guarded.guarded_client(settings, inner=httpx.MockTransport(rec)) as client:
        with pytest.raises(guarded.UrlNotAllowed):
            await client.get("http://169.254.169.254/")


async def test_redirects_are_not_followed() -> None:
    rec = Recorder(httpx.Response(302, headers={"Location": "https://169.254.169.254/"}))
    async with guarded.guarded_client(make_settings(), inner=httpx.MockTransport(rec)) as client:
        resp = await client.get("https://203.0.113.5/start")
    assert resp.status_code == 302
    assert len(rec.requests) == 1


async def test_read_capped() -> None:
    rec = Recorder(httpx.Response(200, content=b"x" * 2000))
    async with (
        guarded.guarded_client(make_settings(), inner=httpx.MockTransport(rec)) as client,
        client.stream("GET", "https://203.0.113.5/big") as resp,
    ):
        with pytest.raises(guarded.ResponseTooLarge):
            await guarded.read_capped(resp, 1000)


def test_display_url_masks_secret_query_params() -> None:
    shown = guarded.display_url("https://h/x/y?state=open&api_key=abc123&token=zz")
    assert shown == "/x/y?state=open&api_key=****&token=****"


# ---------------------------------------------------------------- argument validation


SCHEMA = {
    "type": "object",
    "properties": {
        "repo": {"type": "string", "enum": ["acme/api"]},
        "limit": {"type": "integer", "maximum": 50},
    },
    "required": ["repo"],
    "additionalProperties": False,
}


def test_validate_args() -> None:
    validate_args({"repo": "acme/api", "limit": 10}, SCHEMA)
    for bad in ({"repo": "evil/repo"}, {"limit": 1}, {"repo": "acme/api", "extra": 1}):
        with pytest.raises(ToolRejected) as err:
            validate_args(bad, SCHEMA)
        assert err.value.code == "invalid_arguments"
    with pytest.raises(ToolRejected):
        validate_args({"repo": "acme/api", "x": "y" * 30000}, SCHEMA)


def test_check_schema() -> None:
    check_schema(SCHEMA)
    with pytest.raises(ValueError):
        check_schema({"type": "string"})
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {"a": {"type": 5}}})


def test_fingerprint_tracks_definition_changes() -> None:
    a = ObjectInfo(path="t", kind="tool", name="t", meta={"input_schema": {"type": "object"}})
    b = ObjectInfo(path="t", kind="tool", name="t", meta={"input_schema": {"type": "object"}})
    c = ObjectInfo(
        path="t",
        kind="tool",
        name="t",
        meta={"input_schema": {"type": "object"}},
        requires_confirmation=True,
    )
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()
    assert a.drift_gated and not ObjectInfo(path="x", kind="table", name="x").drift_gated


# ---------------------------------------------------------------- agent engine-tool path


class FakeConfig(EngineConfig):
    pass


class FakeSecret(EngineSecret):
    pass


class FakeEngine(ToolEngine):
    key = "fake"
    config_model: ClassVar[type[EngineConfig]] = FakeConfig
    secret_model: ClassVar[type[EngineSecret]] = FakeSecret

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def test_connection(self, ctx: SourceContext) -> Report:
        return StageRecorder([]).report()

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        return SchemaSnapshot(objects=[])

    def build_tools(self, ctx: SourceContext, exposed: list[ExposedItem]) -> list[ToolSpec]:
        return [ToolSpec(action="list_prs", description="List PRs", parameters=SCHEMA)]

    async def call_tool(
        self,
        ctx: SourceContext,
        action: str,
        args: dict[str, Any],
        exposed: list[ExposedItem],
        *,
        max_rows: int,
    ) -> ToolRun:
        self.calls.append((action, args))
        if args.get("limit") == 13:
            raise ConnectorError("upstream said no")
        if args.get("limit") == 14:
            raise ToolRejected("scope", "not allowed")
        return ToolRun(
            result=QueryResult(
                columns=[ResultColumn(name="number"), ResultColumn(name="title")],
                rows=[[1, "Fix"], [2, "Add"]],
                truncated=False,
                duration_ms=3,
            ),
            display_query="GET /repos/acme/api/pulls",
        )


class MemoryRecorder:
    def __init__(self) -> None:
        self.executions: list[dict[str, Any]] = []

    async def tool_execution(self, **kwargs: Any) -> None:
        self.executions.append(kwargs)

    async def usage(self, *, model: str, usage: Usage) -> None:
        pass


def toolset(engine: FakeEngine) -> Toolset:
    ctx = SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=FakeConfig(),
        secret=FakeSecret(),
        settings=make_settings(),
    )
    ts = Toolset()
    ts.sources["gh"] = ApiSourceTools(
        source_id=ctx.source_id,
        name="GitHub",
        slug="gh",
        engine=engine,
        ctx=ctx,
        exposed=[],
        specs={s.action: s for s in engine.build_tools(ctx, [])},
        max_rows=100,
    )
    return ts


async def run_agent(engine: FakeEngine, rounds: list[Round]) -> tuple[list[Any], MemoryRecorder]:
    recorder = MemoryRecorder()
    agent = Agent(
        provider=ScriptedProvider(rounds),
        toolset=toolset(engine),
        recorder=recorder,
        settings=make_settings(),
    )
    events = [e async for e in agent.run("sys", [], "open PRs?")]
    return events, recorder


async def test_agent_runs_engine_tool_and_records_it() -> None:
    engine = FakeEngine()
    events, recorder = await run_agent(
        engine,
        [Round(calls=[("gh__list_prs", {"repo": "acme/api"})]), Round(text="Two open PRs.")],
    )
    names = [e[0] for e in events]
    assert "tool_started" in names
    result = next(data for name, data in events if name == "tool_result")
    assert result["query"] == "GET /repos/acme/api/pulls"
    assert result["rows"] == [[1, "Fix"], [2, "Add"]]
    assert engine.calls == [("list_prs", {"repo": "acme/api"})]
    assert recorder.executions[0]["status"] == "ok"
    assert recorder.executions[0]["rendered_query"] == "GET /repos/acme/api/pulls"


async def test_agent_rejects_bad_args_before_engine() -> None:
    engine = FakeEngine()
    events, recorder = await run_agent(
        engine,
        [Round(calls=[("gh__list_prs", {"repo": "evil/repo"})]), Round(text="Can't.")],
    )
    err = next(data for name, data in events if name == "tool_error")
    assert err["code"] == "invalid_arguments"
    assert engine.calls == []
    assert recorder.executions[0]["status"] == "rejected"


async def test_agent_reports_engine_errors() -> None:
    engine = FakeEngine()
    events, recorder = await run_agent(
        engine,
        [
            Round(
                calls=[
                    ("gh__list_prs", {"repo": "acme/api", "limit": 13}),
                    ("gh__list_prs", {"repo": "acme/api", "limit": 14}),
                    ("gh__nope", {}),
                ]
            ),
            Round(text="Sorry."),
        ],
    )
    codes = [data["code"] for name, data in events if name == "tool_error"]
    assert codes == ["call_failed", "scope"]
    assert [e["status"] for e in recorder.executions] == ["error", "rejected"]


async def test_tool_defs_and_digest_for_engine_sources() -> None:
    ts = toolset(FakeEngine())
    names = [d.name for d in ts.defs()]
    assert "gh__list_prs" in names
    assert "gh__run_sql" not in names
    assert "gh__*" in ts.digest()


# ---------------------------------------------------------------- untrusted schemas


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "$ref": "http://169.254.169.254/latest/meta-data/iam/"},
        {"type": "object", "properties": {"a": {"$ref": "https://evil.example/s.json"}}},
        {"$id": "http://10.0.0.5/base/", "type": "object", "properties": {"a": {"$ref": "x"}}},
        {"type": "object", "properties": {"a": {"$dynamicRef": "file:///etc/passwd"}}},
    ],
)
def test_remote_references_are_never_fetched(
    schema: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import urllib.request

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("network fetch attempted")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(ToolRejected) as err:
        validate_args({"a": 1}, schema)
    assert err.value.code == "bad_tool_schema"
    with pytest.raises(ValueError):
        check_schema(schema)


def test_local_references_still_work() -> None:
    schema = {
        "type": "object",
        "$defs": {"state": {"type": "string", "enum": ["open", "closed"]}},
        "properties": {"state": {"$ref": "#/$defs/state"}},
        "$schema": "https://json-schema.org/draft/2020-12/schema",
    }
    check_schema(schema)
    validate_args({"state": "open"}, schema)
    with pytest.raises(ToolRejected):
        validate_args({"state": "merged"}, schema)


def test_catastrophic_patterns_are_dropped() -> None:
    evil = {"type": "object", "properties": {"q": {"type": "string", "pattern": "^(a+)+$"}}}
    # Would take minutes with the pattern applied; must return immediately.
    validate_args({"q": "a" * 40 + "!"}, evil)
    fine = {"type": "object", "properties": {"q": {"type": "string", "pattern": r"^[A-Z]+-\d+$"}}}
    with pytest.raises(ToolRejected):
        validate_args({"q": "nope"}, fine)
