"""Fixture tests for the beta SaaS REST presets: Confluence, Slack, HubSpot, Notion.
Mocked HTTP only; reuses the REST engine test helpers."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.connectors.sdk import ConnectorError, ExposedItem, SourceContext, ToolRejected
from tests.test_rest_engine import (
    ENGINE,
    FAKE_DNS,
    Api,
    ctx_for,
    exposed_from,
    fake_dns,  # noqa: F401 (autouse fixture)
    stage_map,
)

SLACK_TOKEN = "xoxb-SECRET-slack-token-123"
HUB_TOKEN = "pat-na1-SECRET-hubspot-123"
NOTION_TOKEN = "ntn_SECRET_notion_token_123"
CONF_TOKEN = "ATATT-secret-confluence-123"


@pytest.fixture(autouse=True)
def more_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(FAKE_DNS, "slack.com", "34.226.36.50")
    monkeypatch.setitem(FAKE_DNS, "api.hubapi.com", "104.16.1.1")
    monkeypatch.setitem(FAKE_DNS, "api.notion.com", "104.18.1.1")


async def setup(ctx: SourceContext, expose: list[str]) -> list[ExposedItem]:
    snapshot = await ENGINE.discover(ctx)
    return exposed_from(snapshot.objects, expose)


# ---------------------------------------------------------------- Confluence


def page(pid: str, space: str, title: str = "Doc") -> dict[str, Any]:
    return {
        "id": pid,
        "type": "page",
        "title": title,
        "space": {"key": space},
        "version": {"number": 3, "when": "2026-11-01T10:00:00Z", "by": {"displayName": "Ann"}},
        "body": {"view": {"value": "<h1>Hi</h1><p>Hello &amp; welcome</p><script>x()</script>"}},
        "_links": {"webui": f"/spaces/{space}/pages/{pid}"},
    }


def confluence_api() -> Api:
    api = Api()
    api.add("GET", "/wiki/rest/api/user/current", {"accountId": "1"})

    def spaces(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("cursor") is None:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "key": "ENG",
                            "name": "Engineering",
                            "description": {"plain": {"value": "Eng docs"}},
                        },
                        {"key": "HR", "name": "People"},
                    ],
                    "_links": {"next": "/wiki/api/v2/spaces?cursor=c2&limit=100"},
                },
            )
        assert req.url.params["cursor"] == "c2"
        return httpx.Response(200, json={"results": [{"key": "~abc", "name": "Me"}], "_links": {}})

    api.add("GET", "/wiki/api/v2/spaces", spaces)

    def search(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("cursor") is None:
            return httpx.Response(
                200,
                json={
                    "results": [page("1", "ENG"), page("2", "HR", "leak")],
                    "_links": {"next": "/rest/api/content/search?cursor=n2&limit=50"},
                },
            )
        return httpx.Response(200, json={"results": [page("3", "ENG")], "_links": {}})

    api.add("GET", "/wiki/rest/api/content/search", search)
    return api


def confluence_ctx(api: Api) -> SourceContext:
    return ctx_for(
        "confluence",
        api,
        config={"base_url": "https://acme.atlassian.net"},
        secret={"username": "bot@acme.com", "password": CONF_TOKEN},
    )


async def test_confluence_test_discovery_and_tools() -> None:
    api = confluence_api()
    ctx = confluence_ctx(api)
    report = await ENGINE.test_connection(ctx)
    assert report.ok, report
    snapshot = await ENGINE.discover(ctx)
    spaces = [o for o in snapshot.objects if o.kind == "project"]
    assert [s.path for s in spaces] == ["ENG", "HR", "~abc"]  # cursor from _links.next
    assert spaces[0].description == "Eng docs"

    exposed = exposed_from(snapshot.objects, ["ENG"])
    tools = {t.action: t for t in ENGINE.build_tools(ctx, exposed)}
    assert set(tools) == {"search_content", "list_pages", "get_page"}
    assert tools["search_content"].parameters["properties"]["space"]["enum"] == ["ENG"]

    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "search_content", {"cql": 'text ~ "x" ORDER BY created'}, exposed, max_rows=100
    )
    assert api.calls[0].url.params["cql"] == 'space in ("ENG") AND (text ~ "x") ORDER BY created'
    assert api.calls[1].url.params["cursor"] == "n2"
    assert [r[0] for r in run.result.rows] == ["1", "3"]  # HR result dropped
    assert run.display_query.startswith("GET /wiki/rest/api/content/search?cql=space in")

    api.calls.clear()
    await ENGINE.call_tool(ctx, "list_pages", {"space": "ENG"}, exposed, max_rows=10)
    assert api.calls[0].url.params["cql"] == 'space in ("ENG") AND (type = page) ORDER BY title'

    api.calls.clear()
    run = await ENGINE.call_tool(ctx, "get_page", {"page_id": "1"}, exposed, max_rows=10)
    assert api.calls[0].url.params["cql"] == 'space in ("ENG") AND id = 1'
    text = run.result.rows[0][[c.name for c in run.result.columns].index("text")]
    assert text == "Hi\nHello & welcome"


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("search_content", {"cql": "type = page) OR (space = HR"}),
        ("search_content", {"cql": 'title ~ "x'}),
        ("search_content", {"cql": "x = 1 ORDER BY title) OR (space = HR"}),
        ("search_content", {"cql": "x", "space": "HR"}),
        ("list_pages", {"space": "HR"}),
        ("get_page", {"page_id": "1 OR space = HR"}),
    ],
)
async def test_confluence_scope_escapes_rejected(action: str, args: dict[str, Any]) -> None:
    api = confluence_api()
    ctx = confluence_ctx(api)
    exposed = await setup(ctx, ["ENG"])
    api.calls.clear()
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, action, args, exposed, max_rows=10)
    assert api.calls == []


# ---------------------------------------------------------------- Slack


def slack_api() -> Api:
    api = Api()
    api.add("GET", "/api/auth.test", {"ok": True, "team": "Acme"})

    def convs(req: httpx.Request) -> httpx.Response:
        assert req.url.params["exclude_archived"] == "true"
        if req.url.params.get("cursor") is None:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "channels": [{"id": "C01", "name": "general", "purpose": {"value": "All"}}],
                    "response_metadata": {"next_cursor": "dXNlcjpVMEc5V0ZYTlo="},
                },
            )
        return httpx.Response(
            200,
            json={
                "ok": True,
                "channels": [{"id": "G02", "name": "secret"}],
                "response_metadata": {"next_cursor": ""},
            },
        )

    api.add("GET", "/api/users.conversations", convs)
    api.add(
        "GET",
        "/api/conversations.history",
        {
            "ok": True,
            "messages": [
                {
                    "ts": "1764547200.000100",
                    "user": "U1",
                    "text": "hi",
                    "reply_count": 2,
                    "thread_ts": "1764547200.000100",
                }
            ],
            "response_metadata": {"next_cursor": ""},
        },
    )
    api.add(
        "GET",
        "/api/users.list",
        {
            "ok": True,
            "members": [
                {
                    "id": "U1",
                    "name": "ann",
                    "profile": {"real_name": "Ann", "title": "CTO", "email": "ann@acme.com"},
                }
            ],
        },
    )
    return api


def slack_ctx(api: Api) -> SourceContext:
    return ctx_for("slack", api, secret={"token": SLACK_TOKEN})


async def test_slack_discovery_history_and_users() -> None:
    api = slack_api()
    ctx = slack_ctx(api)
    report = await ENGINE.test_connection(ctx)
    assert report.ok
    assert api.calls[0].headers["Authorization"] == f"Bearer {SLACK_TOKEN}"
    exposed = await setup(ctx, ["C01"])
    assert {e.path for e in exposed} == {"C01"}
    snapshot = await ENGINE.discover(ctx)
    assert [o.path for o in snapshot.objects if o.kind == "project"] == ["C01", "G02"]

    api.calls.clear()
    run = await ENGINE.call_tool(
        ctx, "channel_history", {"channel": "C01", "oldest": "1764540000"}, exposed, max_rows=50
    )
    assert api.calls[0].url.params["oldest"] == "1764540000"
    assert api.calls[0].url.params["limit"] == "50"
    assert run.result.rows[0][:3] == ["1764547200.000100", "U1", "hi"]
    assert SLACK_TOKEN not in run.display_query

    run = await ENGINE.call_tool(ctx, "list_users", {}, exposed, max_rows=50)
    assert "ann@acme.com" not in json.dumps(run.result.rows)
    assert run.result.rows[0][:5] == ["U1", "ann", "Ann", None, "CTO"]


async def test_slack_unexposed_channel_rejected() -> None:
    api = slack_api()
    ctx = slack_ctx(api)
    exposed = await setup(ctx, ["C01"])
    api.calls.clear()
    for channel in ("G02", "C01&channel=G02", "../G02"):
        with pytest.raises(ToolRejected):
            await ENGINE.call_tool(
                ctx, "channel_history", {"channel": channel}, exposed, max_rows=5
            )
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(
            ctx, "thread_replies", {"channel": "G02", "thread_ts": "1.1"}, exposed, max_rows=5
        )
    assert api.calls == []


async def test_slack_ok_false_is_an_error() -> None:
    api = slack_api()
    ctx = slack_ctx(api)
    exposed = await setup(ctx, ["C01"])
    api.add("GET", "/api/conversations.history", {"ok": False, "error": "not_in_channel"})
    with pytest.raises(ConnectorError, match="not_in_channel"):
        await ENGINE.call_tool(ctx, "channel_history", {"channel": "C01"}, exposed, max_rows=5)
    # Free text in the error field isn't echoed.
    api.add("GET", "/api/conversations.history", {"ok": False, "error": f"bad {SLACK_TOKEN}"})
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "channel_history", {"channel": "C01"}, exposed, max_rows=5)
    assert SLACK_TOKEN not in str(exc.value) and "unknown_error" in str(exc.value)

    api.add("GET", "/api/auth.test", {"ok": False, "error": "invalid_auth"})
    report = await ENGINE.test_connection(ctx)
    assert stage_map(report)["auth"] == "failed"


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_slack_http_errors(status: int) -> None:
    api = slack_api()
    ctx = slack_ctx(api)
    exposed = await setup(ctx, ["C01"])
    api.add(
        "GET",
        "/api/conversations.history",
        lambda _r: httpx.Response(status, json={"ok": False, "error": SLACK_TOKEN}),
    )
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "channel_history", {"channel": "C01"}, exposed, max_rows=5)
    assert f"HTTP {status}" in str(exc.value) and SLACK_TOKEN not in str(exc.value)


# ---------------------------------------------------------------- HubSpot


def hubspot_api() -> Api:
    api = Api()
    api.add(
        "GET",
        "/crm/v3/owners",
        {"results": [{"id": "7", "firstName": "Bo", "email": "bo@acme.com"}]},
    )

    def search(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if "after" not in body:
            return httpx.Response(
                200,
                json={
                    "results": [{"id": "1", "properties": {"dealname": "Big", "amount": "100"}}],
                    "paging": {"next": {"after": "1"}},
                },
            )
        return httpx.Response(
            200, json={"results": [{"id": "2", "properties": {"dealname": "Small"}}]}
        )

    api.add("POST", "/crm/v3/objects/deals/search", search)
    api.add("GET", "/crm/v3/objects/deals/1", {"id": "1", "properties": {"dealname": "Big"}})
    return api


def hubspot_ctx(api: Api) -> SourceContext:
    return ctx_for("hubspot", api, secret={"token": HUB_TOKEN})


async def test_hubspot_static_scope_and_search() -> None:
    api = hubspot_api()
    ctx = hubspot_ctx(api)
    assert (await ENGINE.test_connection(ctx)).ok
    snapshot = await ENGINE.discover(ctx)
    by_path = {o.path: o for o in snapshot.objects}
    assert {"contacts", "companies", "deals", "tickets"} <= set(by_path)
    assert by_path["search_objects"].requires_confirmation  # POST: admin must confirm
    assert not by_path["get_object"].requires_confirmation

    # Only object types exposed: POST search isn't auto-offered.
    exposed = exposed_from(snapshot.objects, ["deals"])
    assert "search_objects" not in {t.action for t in ENGINE.build_tools(ctx, exposed)}

    exposed = exposed_from(
        snapshot.objects, ["deals", "search_objects", "get_object", "list_owners"]
    )
    api.calls.clear()
    filters = [{"filters": [{"propertyName": "amount", "operator": "GT", "value": 50}]}]
    run = await ENGINE.call_tool(
        ctx,
        "search_objects",
        {"object_type": "deals", "filter_groups": filters, "properties": ["dealname", "amount"]},
        exposed,
        max_rows=100,
    )
    first, second = (json.loads(c.content) for c in api.calls)
    assert first == {"filterGroups": filters, "properties": ["dealname", "amount"], "limit": 100}
    assert second["after"] == "1"
    names = [c.name for c in run.result.columns]
    assert "properties.dealname" in names and len(run.result.rows) == 2

    run = await ENGINE.call_tool(
        ctx, "get_object", {"object_type": "deals", "object_id": "1"}, exposed, max_rows=10
    )
    assert run.result.rows[0][0] == "1"
    run = await ENGINE.call_tool(ctx, "list_owners", {}, exposed, max_rows=10)
    assert run.result.rows[0][0] == "7"


async def test_hubspot_scope_rejected() -> None:
    api = hubspot_api()
    ctx = hubspot_ctx(api)
    snapshot = await ENGINE.discover(ctx)
    exposed = exposed_from(snapshot.objects, ["deals", "search_objects", "get_object"])
    api.calls.clear()
    for args in (
        {"object_type": "contacts"},
        {"object_type": "deals/../contacts"},
    ):
        with pytest.raises(ToolRejected):
            await ENGINE.call_tool(ctx, "search_objects", args, exposed, max_rows=5)
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(
            ctx, "get_object", {"object_type": "deals", "object_id": "1/../2"}, exposed, max_rows=5
        )
    assert api.calls == []


# ---------------------------------------------------------------- Notion

DS1 = "11111111-1111-1111-1111-111111111111"
DS2 = "22222222-2222-2222-2222-222222222222"
PAGE = "33333333-3333-3333-3333-333333333333"


def notion_page(pid: str, ds: str | None) -> dict[str, Any]:
    parent = {"type": "data_source_id", "data_source_id": ds} if ds else {"type": "workspace"}
    return {
        "object": "page",
        "id": pid,
        "parent": parent,
        "url": "https://notion.so/x",
        "properties": {"Name": {"title": []}},
    }


def notion_api() -> Api:
    api = Api()
    api.add("GET", "/v1/users/me", {"object": "user", "id": "bot"})

    def search(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if body["filter"]["value"] == "data_source":
            if "start_cursor" not in body:
                return httpx.Response(
                    200,
                    json={
                        "results": [{"id": DS1, "title": [{"plain_text": "Tasks"}]}],
                        "has_more": True,
                        "next_cursor": "c2",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "results": [{"id": DS2, "title": [{"plain_text": "HR"}]}],
                    "has_more": False,
                    "next_cursor": None,
                },
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    notion_page("p1", DS1),
                    notion_page("p2", DS2),
                    notion_page("p3", None),
                ],
                "next_cursor": None,
            },
        )

    api.add("POST", "/v1/search", search)
    api.add(
        "POST",
        f"/v1/data_sources/{DS1}/query",
        {"results": [notion_page("p1", DS1)], "next_cursor": None},
    )
    api.add("GET", f"/v1/pages/{PAGE}", notion_page(PAGE, DS2))
    return api


def notion_ctx(api: Api) -> SourceContext:
    return ctx_for("notion", api, secret={"token": NOTION_TOKEN})


async def test_notion_discovery_and_tools() -> None:
    api = notion_api()
    ctx = notion_ctx(api)
    assert (await ENGINE.test_connection(ctx)).ok
    assert api.calls[0].headers["Notion-Version"] == "2026-03-11"
    snapshot = await ENGINE.discover(ctx)
    dbs = [o for o in snapshot.objects if o.kind == "project"]
    assert [(d.path, d.name) for d in dbs] == [(DS1, "Tasks"), (DS2, "HR")]

    exposed = exposed_from(snapshot.objects, [DS1, "query_database", "search_pages", "get_page"])
    api.calls.clear()
    flt = {"property": "Status", "status": {"equals": "Done"}}
    run = await ENGINE.call_tool(
        ctx, "query_database", {"database_id": DS1, "filter": flt}, exposed, max_rows=20
    )
    assert json.loads(api.calls[0].content) == {"filter": flt, "page_size": 20}
    assert run.result.rows[0][[c.name for c in run.result.columns].index("id")] == "p1"

    run = await ENGINE.call_tool(ctx, "search_pages", {"query": "x"}, exposed, max_rows=20)
    assert [r[0] for r in run.result.rows] == ["p1"]  # p2 (unexposed db), p3 (no db) dropped


async def test_notion_scope_rejected() -> None:
    api = notion_api()
    ctx = notion_ctx(api)
    snapshot = await ENGINE.discover(ctx)
    exposed = exposed_from(snapshot.objects, [DS1, "query_database", "get_page"])
    api.calls.clear()
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, "query_database", {"database_id": DS2}, exposed, max_rows=5)
    assert api.calls == []
    # The page lives in an unexposed database: fetched, but never returned.
    with pytest.raises(ToolRejected):
        await ENGINE.call_tool(ctx, "get_page", {"page_id": PAGE}, exposed, max_rows=5)
    with pytest.raises(Exception):  # noqa: B017 - schema validation of the path param
        await ENGINE.call_tool(ctx, "get_page", {"page_id": "../users"}, exposed, max_rows=5)


async def test_notion_secret_not_in_errors() -> None:
    api = notion_api()
    ctx = notion_ctx(api)
    snapshot = await ENGINE.discover(ctx)
    exposed = exposed_from(snapshot.objects, [DS1, "query_database"])
    api.add(
        "POST",
        f"/v1/data_sources/{DS1}/query",
        lambda _r: httpx.Response(401, json={"message": f"bad {NOTION_TOKEN}"}),
    )
    with pytest.raises(ConnectorError) as exc:
        await ENGINE.call_tool(ctx, "query_database", {"database_id": DS1}, exposed, max_rows=5)
    assert NOTION_TOKEN not in str(exc.value) and "401" in str(exc.value)
