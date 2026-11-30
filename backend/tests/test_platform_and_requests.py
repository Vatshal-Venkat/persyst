"""Connector requests (tenant side) and the platform admin console."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.security import hash_password
from tests.conftest import STRONG_PASSWORD, login, make_client, register

API = "/api/v1"
PLATFORM_EMAIL = "ops@persyst.local"  # internal domain on purpose (regression)


@asynccontextmanager
async def platform_client(app: Any, owner_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO platform_admins (id, email, full_name, password_hash) "
                "VALUES (gen_random_uuid(), :e, 'Ops', :h) ON CONFLICT DO NOTHING"
            ),
            {"e": PLATFORM_EMAIL, "h": hash_password(STRONG_PASSWORD)},
        )
    client = make_client(app)
    resp = await client.post(
        f"{API}/platform/auth/login", json={"email": PLATFORM_EMAIL, "password": STRONG_PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    try:
        yield client
    finally:
        await client.aclose()


async def request_tool(client: AsyncClient, tool: str, **extra: Any) -> Any:
    return await client.post(f"{API}/connector-requests", json={"tool_name": tool, **extra})


# ---------------------------------------------------------------- tenant side


async def test_request_notifies_team(
    app: Any, client: AsyncClient, outbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.state.settings, "platform_team_email", "team@persyst.io")
    tenant_id = (await register(client, company="Acme"))["tenant"]["tenant_id"]
    outbox.outbox.clear()
    resp = await request_tool(
        client,
        "Zendesk",
        use_case="Ticket volume by priority",
        docs_url="https://developer.zendesk.com",
        urgency="high",
        using_workaround=True,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "requested"
    team = [e for e in outbox.outbox if e.to == "team@persyst.io"]
    assert len(team) == 1
    assert "Zendesk" in team[0].subject
    assert tenant_id in team[0].body and "Ticket volume" in team[0].body
    listed = (await client.get(f"{API}/connector-requests")).json()
    assert [r["tool_name"] for r in listed] == ["Zendesk"]


async def test_requesting_an_available_connector_points_to_catalog(client: AsyncClient) -> None:
    await register(client)
    resp = await request_tool(client, "Postgre SQL")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "connector_available"


async def test_request_validation(client: AsyncClient) -> None:
    await register(client)
    assert (await request_tool(client, "Z", docs_url="ftp://x")).status_code == 422
    assert (await request_tool(client, "!!!")).status_code == 422


# ---------------------------------------------------------------- platform console


async def test_platform_login_and_isolation_from_tenant_tokens(
    app: Any, client: AsyncClient, owner_engine: AsyncEngine
) -> None:
    await register(client)
    tenant_access = client.cookies["persyst_access"]
    async with make_client(app) as c:
        bad = await c.post(
            f"{API}/platform/auth/login",
            json={"email": PLATFORM_EMAIL, "password": "wrong-password-1"},
        )
        assert bad.status_code == 401
        # A tenant admin's token is not a platform token.
        resp = await c.get(
            f"{API}/platform/tenants", headers={"Authorization": f"Bearer {tenant_access}"}
        )
        assert resp.status_code == 401

    async with platform_client(app, owner_engine) as platform:
        token = platform.cookies["persyst_platform"]
        # And a platform token is not a tenant token.
        async with make_client(app) as c:
            resp = await c.get(f"{API}/me", headers={"Authorization": f"Bearer {token}"})
            assert resp.status_code == 401
        me = await platform.get(f"{API}/platform/me")
        assert me.json()["email"] == PLATFORM_EMAIL


async def test_platform_lists_tenants_and_suspends(app: Any, owner_engine: AsyncEngine) -> None:
    async with make_client(app) as a, make_client(app) as b:
        tid_a = (await register(a, company="Acme"))["tenant"]["tenant_id"]
        await register(b, company="Beta", username="bert")
        async with platform_client(app, owner_engine) as platform:
            tenants = {t["name"]: t for t in (await platform.get(f"{API}/platform/tenants")).json()}
            assert set(tenants) == {"Acme", "Beta"}
            acme = tenants["Acme"]
            assert (
                acme["tenant_id"] == tid_a and acme["user_count"] == 1 and acme["admin_count"] == 1
            )

            assert (
                await platform.post(f"{API}/platform/tenants/{acme['id']}/suspend")
            ).status_code == 204
            assert (await a.get(f"{API}/me")).status_code == 401  # sessions ended
            assert (await b.get(f"{API}/me")).status_code == 200  # other tenant unaffected
            async with make_client(app) as c:
                assert (await login(c, tid_a, "alice")).status_code == 401

            assert (
                await platform.post(f"{API}/platform/tenants/{acme['id']}/reactivate")
            ).status_code == 204
            async with make_client(app) as c:
                assert (await login(c, tid_a, "alice")).status_code == 200


async def test_request_groups_roll_up_and_notify_requesters(
    app: Any, owner_engine: AsyncEngine, outbox: Any
) -> None:
    async with make_client(app) as a, make_client(app) as b:
        await register(a, company="Acme", email="alice@acme.com")
        await register(b, company="Beta", username="bert", email="bert@beta.com")
        assert (await request_tool(a, "Zendesk")).status_code == 201
        assert (await request_tool(b, " zen-desk ")).status_code == 201

        async with platform_client(app, owner_engine) as platform:
            groups = (await platform.get(f"{API}/platform/connector-requests")).json()
            assert len(groups) == 1 and groups[0]["group_key"] == "zendesk"
            assert groups[0]["request_count"] == 2

            detail = (await platform.get(f"{API}/platform/connector-requests/zendesk")).json()
            assert {r["tenant_name"] for r in detail["requests"]} == {"Acme", "Beta"}

            outbox.outbox.clear()
            resp = await platform.patch(
                f"{API}/platform/connector-requests/zendesk",
                json={"status": "planned", "internal_notes": "Q1 roadmap"},
            )
            assert resp.status_code == 200, resp.text
            assert (
                resp.json()["status"] == "planned" and resp.json()["internal_notes"] == "Q1 roadmap"
            )

        # Both requesters were notified in-app and by email.
        for client in (a, b):
            notes = (await client.get(f"{API}/notifications")).json()
            assert notes["unread"] == 1
            assert "Zendesk is planned" in notes["items"][0]["title"]
            mine = (await client.get(f"{API}/connector-requests")).json()
            assert mine[0]["status"] == "planned"
        assert {e.to for e in outbox.outbox} == {"alice@acme.com", "bert@beta.com"}

        note_id = (await a.get(f"{API}/notifications")).json()["items"][0]["id"]
        assert (await a.post(f"{API}/notifications/{note_id}/read")).status_code == 204
        assert (await a.get(f"{API}/notifications")).json()["unread"] == 0
        # One tenant can't read or mark another's notifications.
        assert (await b.post(f"{API}/notifications/{note_id}/read")).status_code == 404


async def test_platform_role_cannot_read_tenant_tables(platform_engine: AsyncEngine) -> None:
    for stmt in (
        "SELECT * FROM users",
        "SELECT * FROM data_sources",
        "SELECT * FROM tenant_keys",
        "SELECT * FROM persyst_resolve_tenant('AAAAAAAA')",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with platform_engine.connect() as conn:
                await conn.execute(text(stmt))


async def test_app_role_cannot_touch_platform_objects(app_engine: AsyncEngine) -> None:
    for stmt in (
        "SELECT * FROM platform_admins",
        "SELECT * FROM connector_request_groups",
        "SELECT * FROM persyst_platform_tenants()",
        "SELECT persyst_platform_set_tenant_status(gen_random_uuid(), 'suspended')",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with app_engine.connect() as conn:
                await conn.execute(text(stmt))
