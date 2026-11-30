from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from tests.conftest import STRONG_PASSWORD, login, make_client, register, use_csrf

API = "/api/v1"


def _token_from(outbox: Any) -> str:
    return str(outbox.outbox[-1].body.split("accept-invite?token=")[1].split()[0])


async def test_invite_accept_flow(app: Any, client: AsyncClient, outbox: Any) -> None:
    tenant_id = (await register(client, company="Acme"))["tenant"]["tenant_id"]
    resp = await client.post(f"{API}/users/invitations", json={"email": "Bob@Acme.com"})
    assert resp.status_code == 201
    assert resp.json()["email"] == "bob@acme.com"
    token = _token_from(outbox)
    assert tenant_id in outbox.outbox[-1].body

    async with make_client(app) as bob:
        preview = await bob.get(f"{API}/auth/invitations/{token}")
        assert preview.status_code == 200
        assert preview.json()["tenant"] == {"name": "Acme", "tenant_id": tenant_id}

        resp = await bob.post(
            f"{API}/auth/invitations/accept",
            json={
                "token": token,
                "username": "bob",
                "full_name": "Bob",
                "password": STRONG_PASSWORD,
            },
        )
        assert resp.status_code == 201, resp.text
        use_csrf(bob, resp.json())
        assert resp.json()["user"]["role"] == "member"
        # Members can't manage users.
        assert (await bob.get(f"{API}/users")).status_code == 403

        # Token is single use.
        again = await bob.post(
            f"{API}/auth/invitations/accept",
            json={
                "token": token,
                "username": "bob2",
                "full_name": "Bob",
                "password": STRONG_PASSWORD,
            },
        )
        assert again.status_code == 400

    async with make_client(app) as c:
        assert (await login(c, tenant_id, "bob")).status_code == 200

    users = (await client.get(f"{API}/users")).json()
    assert sorted(u["username"] for u in users) == ["alice", "bob"]


async def test_reinvite_revokes_previous_link(app: Any, client: AsyncClient, outbox: Any) -> None:
    await register(client)
    await client.post(f"{API}/users/invitations", json={"email": "bob@acme.com"})
    first = _token_from(outbox)
    await client.post(f"{API}/users/invitations", json={"email": "bob@acme.com"})
    async with make_client(app) as c:
        assert (await c.get(f"{API}/auth/invitations/{first}")).status_code == 400
    pending = (await client.get(f"{API}/users/invitations")).json()
    assert len(pending) == 1


async def test_invite_existing_email_conflicts(client: AsyncClient) -> None:
    await register(client, email="alice@acme.com")
    resp = await client.post(f"{API}/users/invitations", json={"email": "alice@acme.com"})
    assert resp.status_code == 409


async def test_direct_create_forces_password_change(app: Any, client: AsyncClient) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    resp = await client.post(
        f"{API}/users",
        json={
            "username": "carol",
            "email": "carol@acme.com",
            "full_name": "Carol",
            "temporary_password": "temporary-pass-123",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["must_change_password"] is True

    async with make_client(app) as carol:
        assert (await login(carol, tenant_id, "carol", "temporary-pass-123")).status_code == 200
        assert (await carol.get(f"{API}/me")).status_code == 200  # allowed, to route the UI
        blocked = await carol.get(f"{API}/tenant")
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "password_change_required"
        resp = await carol.post(
            f"{API}/auth/password/change",
            json={
                "current_password": "temporary-pass-123",
                "new_password": "my-own-secret-phrase-1",
            },
        )
        assert resp.status_code == 204
        assert (await carol.get(f"{API}/tenant")).status_code == 200


async def test_duplicate_username_in_same_tenant(client: AsyncClient) -> None:
    await register(client, username="alice")
    resp = await client.post(
        f"{API}/users",
        json={
            "username": "ALICE",
            "email": "other@acme.com",
            "full_name": "Other",
            "temporary_password": "temporary-pass-123",
        },
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "username_taken"


async def test_last_admin_is_protected(client: AsyncClient) -> None:
    me = (await register(client))["user"]
    resp = await client.patch(f"{API}/users/{me['id']}", json={"role": "member"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "last_admin"
    resp = await client.delete(f"{API}/users/{me['id']}")
    assert resp.status_code == 409


async def test_promote_then_demote_and_disable(app: Any, client: AsyncClient) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    dave = (
        await client.post(
            f"{API}/users",
            json={
                "username": "dave",
                "email": "dave@acme.com",
                "full_name": "Dave",
                "temporary_password": "temporary-pass-123",
            },
        )
    ).json()
    assert (await client.patch(f"{API}/users/{dave['id']}", json={"role": "admin"})).json()[
        "role"
    ] == "admin"

    async with make_client(app) as d:
        assert (await login(d, tenant_id, "dave", "temporary-pass-123")).status_code == 200
        resp = await client.patch(f"{API}/users/{dave['id']}", json={"status": "disabled"})
        assert resp.status_code == 200
        assert (await d.get(f"{API}/me")).status_code == 401  # sessions revoked
        assert (await login(d, tenant_id, "dave", "temporary-pass-123")).status_code == 401


async def test_tenant_rename_keeps_tenant_id(client: AsyncClient) -> None:
    before = (await register(client))["tenant"]
    resp = await client.patch(f"{API}/tenant", json={"name": "Acme Global"})
    assert resp.status_code == 200
    assert resp.json() == {"name": "Acme Global", "tenant_id": before["tenant_id"]}


async def test_audit_log_records_activity(client: AsyncClient) -> None:
    await register(client)
    await client.post(f"{API}/users/invitations", json={"email": "bob@acme.com"})
    events = (await client.get(f"{API}/audit-events")).json()
    actions = [e["action"] for e in events]
    assert "tenant.registered" in actions and "user.invited" in actions
