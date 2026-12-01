"""GitHub source end to end through the API: create -> test -> schema -> exposure -> chat with
a scripted LLM calling the REST tool. GitHub itself is a mock transport."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from httpx import AsyncClient

import app.connectors.engines.rest.client as rest_client
import app.connectors.guards.http as http_guard
from app.connectors.guards.network import ResolvedTarget, resolve_target
from app.connectors.sdk import SourceContext
from app.llm.scripted import Round
from tests.conftest import register
from tests.test_chat import ask, install, new_conversation, of
from tests.test_rest_engine import FAKE_DNS, GH_TOKEN, Api, github_api

API = "/api/v1"


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Api:
    api = github_api(["acme/api", "acme/web"])

    async def resolve(host: str, port: int, **kw: Any) -> ResolvedTarget:
        ip = FAKE_DNS.get(host.lower())
        if ip is None:
            return await resolve_target(host, port, **kw)
        target = await resolve_target(ip, port, **kw)
        return ResolvedTarget(host=host, port=port, addresses=target.addresses)

    def transport(_ctx: SourceContext) -> httpx.AsyncBaseTransport:
        return api.transport

    monkeypatch.setattr(http_guard, "resolve_target", resolve)
    monkeypatch.setattr(rest_client, "transport", transport)
    return api


async def create_github_source(client: AsyncClient) -> str:
    resp = await client.post(
        f"{API}/sources",
        json={
            "preset_id": "github",
            "name": "GitHub",
            # Hidden fields are fixed by the preset: a client can't redirect the base URL.
            "config": {"base_url": "https://169.254.169.254"},
            "secret": {"token": GH_TOKEN},
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["config"]["base_url"] == "https://api.github.com"
    assert GH_TOKEN not in resp.text
    return str(resp.json()["id"])


async def test_github_source_end_to_end(app: Any, client: AsyncClient, github: Api) -> None:
    await register(client)
    sid = await create_github_source(client)

    tested = await client.post(f"{API}/sources/{sid}/test")
    assert tested.status_code == 200, tested.text
    report = {s["key"]: s["status"] for s in tested.json()["report"]["stages"]}
    assert set(report.values()) == {"passed"}

    schema = (await client.get(f"{API}/sources/{sid}/schema")).json()
    objects = {o["path"]: o for o in schema["objects"]}
    assert objects["acme/api"]["kind"] == "project"
    op = objects["list_pull_requests"]
    assert op["kind"] == "operation" and op["requires_confirmation"] is False
    assert op["details"]["request"]["path"] == "/repos/{repo}/pulls"

    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={"objects": [{"path": "acme/api"}, {"path": "list_pull_requests"}]},
    )
    assert resp.status_code == 200, resp.text

    provider = install(
        app,
        [
            Round(calls=[("github__list_pull_requests", {"repo": "acme/api"})]),
            Round(text="There are 2 open pull requests."),
        ],
    )
    conv = await new_conversation(client)
    github.calls.clear()
    status, events = await ask(client, conv, "Which PRs are open in acme/api?")
    assert status == 200

    tool = next(t for t in provider.requests[0].tools if t.name == "github__list_pull_requests")
    assert tool.parameters["properties"]["repo"]["enum"] == ["acme/api"]
    system = provider.requests[0].messages[0].content or ""
    assert "acme/api" in system and "acme/web" not in system

    result = of(events, "tool_result")[0]
    assert result["source_id"] == sid
    assert result["query"] == "GET /repos/acme/api/pulls?state=open"
    assert result["columns"][0]["name"] == "number"
    assert [row[0] for row in result["rows"]] == [1, 2]
    assert github.calls[0].headers["Authorization"] == f"Bearer {GH_TOKEN}"
    assert GH_TOKEN not in str(events)


async def test_unexposed_repo_rejected_in_chat(app: Any, client: AsyncClient, github: Api) -> None:
    await register(client)
    sid = await create_github_source(client)
    assert (await client.post(f"{API}/sources/{sid}/test")).status_code == 200
    await client.put(
        f"{API}/sources/{sid}/exposure",
        json={"objects": [{"path": "acme/api"}, {"path": "list_pull_requests"}]},
    )
    install(
        app,
        [
            Round(calls=[("github__list_pull_requests", {"repo": "acme/web"})]),
            Round(text="I can't access that repository."),
        ],
    )
    conv = await new_conversation(client)
    github.calls.clear()
    status, events = await ask(client, conv, "PRs in acme/web?")
    assert status == 200
    assert of(events, "tool_result") == []
    assert of(events, "tool_error")[0]["code"] == "invalid_arguments"
    assert github.calls == []  # nothing was sent
