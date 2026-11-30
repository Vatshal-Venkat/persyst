"""Cross-tenant isolation: the most important tests in the suite."""

from __future__ import annotations

import uuid
from typing import Any

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.security import create_access_token
from tests.conftest import make_client, register

API = "/api/v1"


async def _two_tenants(app: Any) -> tuple[AsyncClient, AsyncClient, dict[str, Any], dict[str, Any]]:
    a, b = make_client(app), make_client(app)
    body_a = await register(a, company="Acme", username="alice")
    body_b = await register(b, company="Beta", username="bert")
    return a, b, body_a, body_b


async def test_api_never_crosses_tenants(app: Any) -> None:
    a, b, _, body_b = await _two_tenants(app)
    try:
        bert_id = body_b["user"]["id"]
        # Listing shows only own tenant.
        assert [u["username"] for u in (await a.get(f"{API}/users")).json()] == ["alice"]
        # Touching another tenant's user by id looks exactly like a missing user.
        resp = await a.patch(f"{API}/users/{bert_id}", json={"role": "member"})
        assert resp.status_code == 404
        assert (await a.delete(f"{API}/users/{bert_id}")).status_code == 404
        # Audit logs are separate.
        events_a = (await a.get(f"{API}/audit-events")).json()
        assert all(e["target_id"] != bert_id for e in events_a)
        # B is untouched.
        assert (await b.get(f"{API}/me")).json()["user"]["role"] == "admin"
    finally:
        await a.aclose()
        await b.aclose()


async def test_validly_signed_token_with_wrong_tenant_is_rejected_by_rls(
    app: Any, owner_engine: AsyncEngine
) -> None:
    """Simulates a server bug that mints a token pairing tenant A's user/session with
    tenant B's id. RLS scopes the lookup to tenant B, so A's rows aren't visible: 401."""
    a, b, body_a, _ = await _two_tenants(app)
    await a.aclose()
    await b.aclose()
    async with owner_engine.connect() as conn:
        beta_id = await conn.scalar(text("SELECT id FROM tenants WHERE name = 'Beta'"))
        alice_session = await conn.scalar(
            text("SELECT id FROM auth_sessions WHERE user_id = :u"), {"u": body_a["user"]["id"]}
        )
    forged = create_access_token(
        user_id=uuid.UUID(body_a["user"]["id"]),
        tenant_id=beta_id,
        session_id=alice_session,
        role="admin",
        settings=app.state.settings,
    )
    async with make_client(app) as c:
        resp = await c.get(f"{API}/users", headers={"Authorization": f"Bearer {forged}"})
    assert resp.status_code == 401


async def test_token_signed_with_another_key_is_rejected(app: Any) -> None:
    a, b, body_a, _ = await _two_tenants(app)
    await a.aclose()
    await b.aclose()
    bad = jwt.encode(
        {
            "sub": body_a["user"]["id"],
            "tid": str(uuid.uuid4()),
            "sid": str(uuid.uuid4()),
            "role": "admin",
            "typ": "access",
            "iss": "persyst",
            "iat": 0,
            "exp": 2**31,
        },
        "some-other-secret-that-is-long-enough-123",
        algorithm="HS256",
    )
    async with make_client(app) as c:
        assert (
            await c.get(f"{API}/me", headers={"Authorization": f"Bearer {bad}"})
        ).status_code == 401


async def test_db_without_tenant_context_sees_nothing(app: Any, app_engine: AsyncEngine) -> None:
    a, b, _, _ = await _two_tenants(app)
    await a.aclose()
    await b.aclose()
    async with app_engine.connect() as conn:
        for table in ("tenants", "users", "auth_sessions", "audit_events"):
            count = await conn.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            assert count == 0, table


async def test_db_with_tenant_context_sees_only_that_tenant(
    app: Any, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    a, b, _, _ = await _two_tenants(app)
    await a.aclose()
    await b.aclose()
    async with owner_engine.connect() as conn:
        acme_id = await conn.scalar(text("SELECT id FROM tenants WHERE name = 'Acme'"))
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)}
        )
        names = (await conn.execute(text("SELECT username FROM users"))).scalars().all()
        assert names == ["alice"]
        tenants = (await conn.execute(text("SELECT name FROM tenants"))).scalars().all()
        assert tenants == ["Acme"]


async def test_db_rejects_writes_into_another_tenant(
    app: Any, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    a, b, _, _ = await _two_tenants(app)
    await a.aclose()
    await b.aclose()
    async with owner_engine.connect() as conn:
        acme_id = await conn.scalar(text("SELECT id FROM tenants WHERE name = 'Acme'"))
        beta_id = await conn.scalar(text("SELECT id FROM tenants WHERE name = 'Beta'"))
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)}
            )
            await conn.execute(
                text(
                    "INSERT INTO users"
                    " (id, tenant_id, username, email, full_name, password_hash, role)"
                    " VALUES (:id, :tid, 'mallory', 'm@x.com', 'M', 'x', 'admin')"
                ),
                {"id": str(uuid.uuid4()), "tid": str(beta_id)},
            )
    # And updates to the other tenant's rows silently match nothing.
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)}
        )
        result = await conn.execute(
            text("UPDATE users SET role = 'member' WHERE tenant_id = :tid"), {"tid": str(beta_id)}
        )
        assert result.rowcount == 0


async def test_audit_log_is_append_only_for_app_role(app: Any, app_engine: AsyncEngine) -> None:
    a = make_client(app)
    await register(a)
    await a.aclose()
    for stmt in ("UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with app_engine.begin() as conn:
                await conn.execute(text(stmt))


async def test_app_role_cannot_bypass_rls(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
            )
        ).one()
        assert row == (False, False)
        owner = await conn.scalar(
            text("SELECT tableowner FROM pg_tables WHERE tablename = 'users'")
        )
        assert owner != await conn.scalar(text("SELECT current_user"))


async def test_resolve_tenant_function_exposes_only_minimal_fields(
    app: Any, app_engine: AsyncEngine
) -> None:
    a = make_client(app)
    tenant_id = (await register(a))["tenant"]["tenant_id"].replace("-", "")
    await a.aclose()
    async with app_engine.connect() as conn:
        row = (
            (await conn.execute(text("SELECT * FROM persyst_resolve_tenant(:c)"), {"c": tenant_id}))
            .mappings()
            .one()
        )
        assert set(row.keys()) == {"id", "status", "name"}
