from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from tests.conftest import STRONG_PASSWORD, login, make_client, register

API = "/api/v1"


async def test_register_creates_tenant_and_signs_in(client: AsyncClient, outbox: Any) -> None:
    body = await register(client, company="Acme Corp", username="Alice")
    tenant_id = body["tenant"]["tenant_id"]
    assert len(tenant_id) == 9 and tenant_id[4] == "-"
    assert body["tenant"]["name"] == "Acme Corp"
    assert body["user"]["username"] == "alice"  # normalized
    assert body["user"]["role"] == "admin"
    assert "persyst_access" in client.cookies and "persyst_csrf" in client.cookies

    me = await client.get(f"{API}/me")
    assert me.status_code == 200
    assert me.json()["tenant"]["tenant_id"] == tenant_id

    welcome = [e for e in outbox.outbox if "Tenant ID" in e.subject]
    assert welcome and tenant_id in welcome[0].body


async def test_same_company_name_gets_distinct_tenant_ids(app: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        t1 = (await register(a, company="Acme", username="alice"))["tenant"]["tenant_id"]
        t2 = (await register(b, company="Acme", username="alice"))["tenant"]["tenant_id"]
    assert t1 != t2


async def test_same_username_in_two_tenants_logs_into_the_right_one(app: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        t1 = (await register(a, company="Acme", username="john"))["tenant"]["tenant_id"]
        t2 = (await register(b, company="Beta", username="john"))["tenant"]["tenant_id"]

    async with make_client(app) as c:
        resp = await login(c, t2, "john")
        assert resp.status_code == 200
        assert resp.json()["tenant"]["name"] == "Beta"
        assert (await c.get(f"{API}/me")).json()["tenant"]["tenant_id"] == t2

    async with make_client(app) as c:
        resp = await login(c, t1.lower().replace("-", ""), "JOHN")  # input is normalized
        assert resp.status_code == 200
        assert resp.json()["tenant"]["name"] == "Acme"


async def test_login_errors_are_generic(app: Any, client: AsyncClient) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    async with make_client(app) as c:
        wrong_pw = await login(c, tenant_id, "alice", "not-the-password-123")
        no_user = await login(c, tenant_id, "nobody")
        no_tenant = await login(c, "ZZZZ-ZZZZ", "alice")
        garbage = await login(c, "???", "alice")
    bodies = {r.status_code for r in (wrong_pw, no_user, no_tenant, garbage)}
    assert bodies == {401}
    messages = {r.json()["error"]["message"] for r in (wrong_pw, no_user, no_tenant, garbage)}
    assert len(messages) == 1


async def test_lockout_applies_to_real_and_unknown_accounts_alike(
    app: Any, client: AsyncClient
) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    async with make_client(app) as c:
        for _ in range(5):
            assert (await login(c, tenant_id, "alice", "wrong-password-xyz")).status_code == 401
            assert (await login(c, tenant_id, "ghost", "wrong-password-xyz")).status_code == 401
        # Locked now, even with the right password, and identically for the unknown user.
        assert (await login(c, tenant_id, "alice")).status_code == 429
        assert (await login(c, tenant_id, "ghost")).status_code == 429


async def test_weak_password_rejected(client: AsyncClient) -> None:
    resp = await client.post(
        f"{API}/auth/register",
        json={
            "company_name": "Acme",
            "full_name": "Alice",
            "email": "alice@acme.com",
            "username": "alice",
            "password": "short",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "weak_password"
    assert "short" not in resp.text  # input is never echoed


async def test_invalid_username_rejected(client: AsyncClient) -> None:
    resp = await client.post(
        f"{API}/auth/register",
        json={
            "company_name": "Acme",
            "full_name": "Alice",
            "email": "alice@acme.com",
            "username": "a!",
            "password": STRONG_PASSWORD,
        },
    )
    assert resp.status_code == 422


async def test_csrf_required_for_cookie_authenticated_writes(client: AsyncClient) -> None:
    await register(client)
    del client.headers["X-CSRF-Token"]
    resp = await client.patch(f"{API}/me", json={"full_name": "Alice B"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_failed"
    # Reads don't need it.
    assert (await client.get(f"{API}/me")).status_code == 200


async def test_bearer_token_needs_no_csrf(app: Any, client: AsyncClient) -> None:
    await register(client)
    access = client.cookies["persyst_access"]
    async with make_client(app) as bare:
        resp = await bare.patch(
            f"{API}/me",
            json={"full_name": "Alice B"},
            headers={"Authorization": f"Bearer {access}"},
        )
    assert resp.status_code == 200
    assert resp.json()["full_name"] == "Alice B"


async def test_refresh_rotates_and_detects_reuse(app: Any, client: AsyncClient) -> None:
    await register(client)
    old_refresh = client.cookies.get("persyst_refresh", path="/api/v1/auth")
    assert old_refresh

    resp = await client.post(f"{API}/auth/refresh")
    assert resp.status_code == 200
    new_refresh = client.cookies.get("persyst_refresh", path="/api/v1/auth")
    assert new_refresh and new_refresh != old_refresh

    # Replaying the old refresh token is treated as theft: the whole session is revoked.
    async with make_client(app) as attacker:
        attacker.cookies.set("persyst_refresh", old_refresh, path="/api/v1/auth")
        assert (await attacker.post(f"{API}/auth/refresh")).status_code == 401
    assert (await client.post(f"{API}/auth/refresh")).status_code == 401
    assert (await client.get(f"{API}/me")).status_code == 401


async def test_logout_ends_session_immediately(app: Any, client: AsyncClient) -> None:
    await register(client)
    access = client.cookies["persyst_access"]
    assert (await client.post(f"{API}/auth/logout")).status_code == 204
    async with make_client(app) as c:
        resp = await c.get(f"{API}/me", headers={"Authorization": f"Bearer {access}"})
    assert resp.status_code == 401


async def test_tampered_token_rejected(app: Any) -> None:
    async with make_client(app) as c:
        resp = await c.get(f"{API}/me", headers={"Authorization": "Bearer abc.def.ghi"})
    assert resp.status_code == 401


async def test_change_password_revokes_other_sessions(app: Any, client: AsyncClient) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    async with make_client(app) as other:
        assert (await login(other, tenant_id, "alice")).status_code == 200
        resp = await client.post(
            f"{API}/auth/password/change",
            json={"current_password": STRONG_PASSWORD, "new_password": "another-long-passphrase"},
        )
        assert resp.status_code == 204
        assert (await other.get(f"{API}/me")).status_code == 401
    assert (await client.get(f"{API}/me")).status_code == 200
    async with make_client(app) as c:
        assert (await login(c, tenant_id, "alice", "another-long-passphrase")).status_code == 200


async def test_forgot_and_reset_password(app: Any, client: AsyncClient, outbox: Any) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    outbox.outbox.clear()
    async with make_client(app) as anon:
        resp = await anon.post(
            f"{API}/auth/password/forgot",
            json={"tenant_id": tenant_id, "username_or_email": "alice@acme.com"},
        )
        assert resp.status_code == 202
        assert len(outbox.outbox) == 1
        link = outbox.outbox[0].body.split("reset-password?token=")[1].split()[0]

        resp = await anon.post(
            f"{API}/auth/password/reset",
            json={"token": link, "new_password": "brand-new-passphrase-1"},
        )
        assert resp.status_code == 204
        # Single use.
        resp = await anon.post(
            f"{API}/auth/password/reset",
            json={"token": link, "new_password": "brand-new-passphrase-2"},
        )
        assert resp.status_code == 400

    assert (await client.get(f"{API}/me")).status_code == 401  # old sessions revoked
    async with make_client(app) as c:
        assert (await login(c, tenant_id, "alice", "brand-new-passphrase-1")).status_code == 200


async def test_forgot_password_unknown_account_looks_identical(
    client: AsyncClient, outbox: Any
) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    outbox.outbox.clear()
    resp = await client.post(
        f"{API}/auth/password/forgot",
        json={"tenant_id": tenant_id, "username_or_email": "nobody"},
    )
    assert resp.status_code == 202
    assert outbox.outbox == []


async def test_forgot_tenant_id_emails_every_company(app: Any, outbox: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        t1 = await register(a, company="Acme", username="sam", email="sam@x.com")
        t2 = await register(b, company="Beta", username="sam2", email="SAM@x.com")
    outbox.outbox.clear()
    async with make_client(app) as c:
        resp = await c.post(f"{API}/auth/tenant-id/forgot", json={"email": "Sam@X.com"})
        assert resp.status_code == 202
        assert len(outbox.outbox) == 1
        body = outbox.outbox[0].body
        assert t1["tenant"]["tenant_id"] in body and t2["tenant"]["tenant_id"] in body

        outbox.outbox.clear()
        resp = await c.post(f"{API}/auth/tenant-id/forgot", json={"email": "nobody@x.com"})
        assert resp.status_code == 202
        assert outbox.outbox == []


async def test_health(client: AsyncClient) -> None:
    assert (await client.get(f"{API}/healthz")).json() == {"status": "up", "database": None}
    ready = await client.get(f"{API}/readyz")
    assert ready.status_code == 200 and ready.json()["database"] == "up"
    assert ready.headers["x-content-type-options"] == "nosniff"
    assert "x-request-id" in ready.headers
