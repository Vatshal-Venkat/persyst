"""Data sources end to end against a real Postgres 'customer' database."""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import STRONG_PASSWORD, CustomerDb, login, make_client, register, use_csrf

API = "/api/v1"


def pg_payload(
    db: CustomerDb, *, user: str | None = None, name: str = "Sales DB", **cfg: Any
) -> dict[str, Any]:
    username = user or db.reader
    return {
        "preset_id": "postgres",
        "name": name,
        "config": {
            "host": db.host,
            "port": db.port,
            "database": db.database,
            "username": username,
            "sslmode": "disable",
            **cfg,
        },
        "secret": {"password": f"pw-{username}"},
    }


async def create_and_test(client: AsyncClient, db: CustomerDb, **kw: Any) -> dict[str, Any]:
    created = await client.post(f"{API}/sources", json=pg_payload(db, **kw))
    assert created.status_code == 201, created.text
    resp = await client.post(f"{API}/sources/{created.json()['id']}/test")
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def stages(report: dict[str, Any]) -> dict[str, str]:
    return {s["key"]: s["status"] for s in report["stages"]}


async def test_create_stores_secret_encrypted(
    client: AsyncClient, customer_db: CustomerDb, owner_engine: AsyncEngine
) -> None:
    await register(client)
    resp = await client.post(f"{API}/sources", json=pg_payload(customer_db))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "draft"
    assert body["secret_fields"] == ["password"]
    assert "pw-acme_reader" not in resp.text
    assert body["config"]["sslmode"] == "disable" and "password" not in body["config"]

    async with owner_engine.connect() as conn:
        blob = await conn.scalar(text("SELECT secret_enc FROM data_sources"))
        key = await conn.scalar(text("SELECT wrapped_dek FROM tenant_keys"))
    assert blob.startswith(b"PS1") and b"pw-acme_reader" not in blob
    assert key is not None and len(key) > 32


async def test_successful_test_discovers_schema(
    client: AsyncClient, customer_db: CustomerDb
) -> None:
    await register(client)
    result = await create_and_test(client, customer_db)
    report = stages(result["report"])
    assert report == {
        "network": "passed",
        "tls": "warning",  # sslmode=disable is allowed in tests only
        "auth": "passed",
        "privileges": "passed",
        "metadata": "passed",
    }
    assert result["source"]["status"] == "connected"
    assert result["source"]["schema_synced_at"] is not None

    schema = (await client.get(f"{API}/sources/{result['source']['id']}/schema")).json()
    paths = {o["path"]: o for o in schema["objects"]}
    # Only what the read-only user can SELECT is discovered (not internal.audit_trail).
    assert set(paths) == {"public.customers", "public.orders", "public.order_totals"}
    assert paths["public.order_totals"]["kind"] == "view"
    cols = {c["name"]: c for c in paths["public.customers"]["columns"]}
    assert cols["email"]["pii_suspect"] is True and cols["region"]["pii_suspect"] is False
    assert all(not o["exposed"] for o in schema["objects"])  # nothing exposed by default


async def test_writer_user_gets_privilege_warning(
    client: AsyncClient, customer_db: CustomerDb
) -> None:
    await register(client)
    result = await create_and_test(client, customer_db, user=customer_db.writer)
    privileges = next(s for s in result["report"]["stages"] if s["key"] == "privileges")
    assert privileges["status"] == "warning"
    assert "INSERT on public.orders" in privileges["detail"]
    assert result["source"]["status"] == "connected"  # warning, not failure


async def test_bad_user_fails_at_auth(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    result = await create_and_test(client, customer_db, user="nobody_here")
    assert stages(result["report"]) == {
        "network": "passed",
        "tls": "warning",  # sslmode=disable
        "auth": "failed",
        "privileges": "skipped",
        "metadata": "skipped",
    }
    assert result["source"]["status"] == "error"
    assert result["source"]["last_error"]
    assert "pw-nobody_here" not in str(result)


async def test_missing_database_fails_at_auth(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    result = await create_and_test(client, customer_db, database="does_not_exist")
    auth = next(s for s in result["report"]["stages"] if s["key"] == "auth")
    assert auth["status"] == "failed" and "doesn't exist" in auth["detail"]


async def test_closed_port_fails_at_network(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    result = await create_and_test(client, customer_db, port=1)
    assert stages(result["report"])["network"] == "failed"


async def test_private_hosts_blocked_in_production_mode(
    app: Any, client: AsyncClient, customer_db: CustomerDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    await register(client)
    monkeypatch.setattr(app.state.settings, "connector_allow_private_hosts", False)
    result = await create_and_test(client, customer_db)
    network = result["report"]["stages"][0]
    assert network["status"] == "failed" and "Blocked" in network["detail"]


async def test_metadata_ip_always_blocked(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    result = await create_and_test(client, customer_db, host="169.254.169.254", port=80)
    assert result["report"]["stages"][0]["status"] == "failed"


async def test_unencrypted_refused_when_tls_required(
    app: Any, client: AsyncClient, customer_db: CustomerDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    await register(client)
    monkeypatch.setattr(app.state.settings, "connector_require_tls", True)
    result = await create_and_test(client, customer_db)
    assert stages(result["report"])["tls"] == "failed"


async def test_exposure_and_hidden_columns(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    sid = (await create_and_test(client, customer_db))["source"]["id"]
    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={
            "objects": [
                {
                    "path": "public.orders",
                    "description": "One row per order",
                    "synonyms": ["sales"],
                },
                {
                    "path": "public.customers",
                    "columns": [
                        {"name": "email", "hidden": True},
                        {"name": "region", "description": "Sales region code"},
                    ],
                },
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    objects = {o["path"]: o for o in resp.json()["objects"]}
    assert objects["public.orders"]["exposed"] and objects["public.orders"]["synonyms"] == ["sales"]
    assert not objects["public.order_totals"]["exposed"]
    cols = {c["name"]: c for c in objects["public.customers"]["columns"]}
    assert cols["email"]["hidden"] and cols["region"]["description"] == "Sales region code"
    assert (await client.get(f"{API}/sources/{sid}")).json()["exposed_count"] == 2

    bad = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={
            "objects": [
                {"path": "internal.audit_trail"},
                {"path": "public.orders", "columns": [{"name": "nope"}]},
            ]
        },
    )
    assert bad.status_code == 422
    assert len(bad.json()["error"]["fields"]) == 2


async def test_schema_refresh_reports_drift(
    client: AsyncClient, customer_db: CustomerDb, pg_admin_url: str
) -> None:
    await register(client)
    sid = (await create_and_test(client, customer_db))["source"]["id"]
    await client.put(
        f"{API}/sources/{sid}/exposure", json={"objects": [{"path": "public.order_totals"}]}
    )
    base = pg_admin_url.rsplit("/", 1)[0]
    conn = await asyncpg.connect(f"{base}/{customer_db.database}")
    try:
        await conn.execute("CREATE TABLE refunds (id serial, amount numeric)")
        await conn.execute("GRANT SELECT ON refunds TO acme_reader")
        await conn.execute("ALTER TABLE customers ADD COLUMN tier text")
        await conn.execute("DROP VIEW order_totals")
        resp = await client.post(f"{API}/sources/{sid}/schema/refresh")
        assert resp.status_code == 200, resp.text
        schema = resp.json()
        assert schema["version"] == 2
        assert schema["diff"]["added"] == ["public.refunds"]
        assert schema["diff"]["removed"] == ["public.order_totals"]
        assert schema["diff"]["changed"]["public.customers"]["added_columns"] == ["tier"]
        assert schema["stale_exposures"] == ["public.order_totals"]
    finally:
        await conn.execute("DROP TABLE IF EXISTS refunds")
        await conn.execute("ALTER TABLE customers DROP COLUMN IF EXISTS tier")
        await conn.execute(
            "CREATE OR REPLACE VIEW order_totals AS "
            "SELECT customer_id, sum(amount) AS total FROM orders GROUP BY 1"
        )
        await conn.execute("GRANT SELECT ON order_totals TO acme_reader, acme_writer")
        await conn.close()


async def test_config_and_secret_changes_require_retest(
    client: AsyncClient, customer_db: CustomerDb
) -> None:
    await register(client)
    sid = (await create_and_test(client, customer_db))["source"]["id"]
    resp = await client.patch(f"{API}/sources/{sid}", json={"config": {"schemas": ["public"]}})
    assert resp.json()["status"] == "draft"
    assert resp.json()["config"]["schemas"] == ["public"]
    assert resp.json()["config"]["host"] == customer_db.host  # merged, not replaced

    resp = await client.put(
        f"{API}/sources/{sid}/secret", json={"secret": {"password": "rotated-pw"}}
    )
    assert resp.status_code == 200 and resp.json()["status"] == "draft"
    assert "rotated-pw" not in resp.text
    result = (await client.post(f"{API}/sources/{sid}/test")).json()
    assert result["source"]["status"] == "connected"


async def test_disable_enable_delete(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    sid = (await create_and_test(client, customer_db))["source"]["id"]
    assert (await client.post(f"{API}/sources/{sid}/disable")).json()["status"] == "disabled"
    assert (await client.post(f"{API}/sources/{sid}/enable")).json()["status"] == "connected"
    assert (await client.delete(f"{API}/sources/{sid}")).status_code == 204
    assert (await client.get(f"{API}/sources/{sid}")).status_code == 404


async def test_validation_errors(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    payload = pg_payload(customer_db)
    payload["config"]["host"] = "postgres://user@db.example.com/x"
    payload["config"]["port"] = 70000
    resp = await client.post(f"{API}/sources", json=payload)
    assert resp.status_code == 422
    locs = {tuple(f["loc"]) for f in resp.json()["error"]["fields"]}
    assert ("body", "config", "host") in locs and ("body", "config", "port") in locs

    payload = pg_payload(customer_db)
    payload["secret"] = {"password": ""}
    assert (await client.post(f"{API}/sources", json=payload)).status_code == 422

    payload = pg_payload(customer_db)
    payload["config"]["unexpected"] = 1
    assert (await client.post(f"{API}/sources", json=payload)).status_code == 422


async def test_name_unique_and_presets(client: AsyncClient, customer_db: CustomerDb) -> None:
    await register(client)
    assert (await client.post(f"{API}/sources", json=pg_payload(customer_db))).status_code == 201
    dup = await client.post(f"{API}/sources", json=pg_payload(customer_db))
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "name_taken"

    soon = pg_payload(customer_db, name="Salesforce")
    soon["preset_id"] = "salesforce"
    assert (await client.post(f"{API}/sources", json=soon)).json()["error"][
        "code"
    ] == "connector_coming_soon"

    other = pg_payload(customer_db, name="Other")
    other["preset_id"] = "other-sql"
    assert (await client.post(f"{API}/sources", json=other)).status_code == 422
    other["profile"] = "postgres"
    created = await client.post(f"{API}/sources", json=other)
    assert created.status_code == 201
    result = (await client.post(f"{API}/sources/{created.json()['id']}/test")).json()
    assert result["source"]["status"] == "connected"


async def test_members_and_access_control(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    open_src = (await create_and_test(client, customer_db, name="Open"))["source"]["id"]
    restricted = (await create_and_test(client, customer_db, name="Restricted"))["source"]["id"]
    bob = (
        await client.post(
            f"{API}/users",
            json={
                "username": "bob",
                "email": "bob@acme.com",
                "full_name": "Bob",
                "temporary_password": STRONG_PASSWORD,
            },
        )
    ).json()
    await client.put(f"{API}/sources/{restricted}/access", json={"scope": "users", "user_ids": []})

    async with make_client(app) as member:
        resp = await login(member, tenant_id, "bob")
        await member.post(
            f"{API}/auth/password/change",
            json={"current_password": STRONG_PASSWORD, "new_password": "a-fresh-passphrase-22"},
        )
        use_csrf(member, resp.json())
        names = [s["name"] for s in (await member.get(f"{API}/sources")).json()]
        assert names == ["Open"]
        # Members can't see source details, create, or test.
        assert (await member.get(f"{API}/sources/{open_src}")).status_code == 403
        assert (
            await member.post(f"{API}/sources", json=pg_payload(customer_db))
        ).status_code == 403
        assert (await member.post(f"{API}/sources/{open_src}/test")).status_code == 403

        access = await client.put(
            f"{API}/sources/{restricted}/access", json={"scope": "users", "user_ids": [bob["id"]]}
        )
        assert access.json() == {"scope": "users", "user_ids": [bob["id"]]}
        names = [s["name"] for s in (await member.get(f"{API}/sources")).json()]
        assert names == ["Open", "Restricted"]


async def test_sources_are_tenant_isolated(
    app: Any, customer_db: CustomerDb, app_engine: AsyncEngine
) -> None:
    async with make_client(app) as a, make_client(app) as b:
        await register(a, company="Acme", username="alice")
        await register(b, company="Beta", username="bert")
        sid = (await create_and_test(a, customer_db))["source"]["id"]
        assert (await b.get(f"{API}/sources")).json() == []
        for method, path in [
            ("GET", f"/sources/{sid}"),
            ("GET", f"/sources/{sid}/schema"),
            ("POST", f"/sources/{sid}/test"),
            ("PUT", f"/sources/{sid}/secret"),
            ("DELETE", f"/sources/{sid}"),
        ]:
            kwargs: dict[str, Any] = (
                {"json": {"secret": {"password": "x"}}} if method == "PUT" else {}
            )
            resp = await b.request(method, f"{API}{path}", **kwargs)
            assert resp.status_code == 404, (method, path, resp.text)
    async with app_engine.connect() as conn:
        for table in ("data_sources", "tenant_keys", "schema_snapshots"):
            assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0  # noqa: S608
