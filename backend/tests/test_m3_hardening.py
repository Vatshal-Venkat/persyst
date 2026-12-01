"""Fixes from the M3 security review: body limits, credentials bound to destinations,
drift re-approval, stale-view saves, IPv6 ranges."""

from __future__ import annotations

import ipaddress
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.connectors.guards.network import BlockedTarget, check_ip
from tests.conftest import register

API = "/api/v1"


async def test_oversized_bodies_rejected_before_parsing(client: AsyncClient) -> None:
    await register(client)
    resp = await client.post(
        f"{API}/sources",
        content=b"x" * (3 * 1024 * 1024),
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "payload_too_large"


@pytest.mark.parametrize(
    "ip", ["64:ff9b::a9fe:a9fe", "2002:a9fe:a9fe::1", "::a9fe:a9fe", "fec0::1", "64:ff9b:1::1"]
)
def test_ipv6_forms_embedding_ipv4_blocked(ip: str) -> None:
    with pytest.raises(BlockedTarget):
        check_ip(ipaddress.ip_address(ip), allow_private=True)


async def _github_source(client: AsyncClient) -> str:
    resp = await client.post(
        f"{API}/sources",
        json={
            "preset_id": "custom-rest",
            "name": "API",
            "config": {"base_url": "https://203.0.113.5", "auth_type": "bearer"},
            "secret": {"token": "tok-123456"},
        },
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_changing_destination_clears_credentials(
    client: AsyncClient, owner_engine: AsyncEngine
) -> None:
    await register(client)
    sid = await _github_source(client)
    # Renaming keeps the credentials...
    assert (await client.patch(f"{API}/sources/{sid}", json={"name": "API 2"})).status_code == 200
    # ...pointing it somewhere else drops them.
    resp = await client.patch(
        f"{API}/sources/{sid}", json={"config": {"base_url": "https://203.0.113.9"}}
    )
    assert resp.status_code == 200
    async with owner_engine.connect() as conn:
        enc = await conn.scalar(
            text("SELECT secret_enc FROM data_sources WHERE id = :i"), {"i": sid}
        )
    assert enc is None
    assert (await client.post(f"{API}/sources/{sid}/test")).json()["error"][
        "code"
    ] == "missing_credentials"


async def _snapshot_with(
    owner_engine: AsyncEngine, sid: str, objects: list[dict[str, Any]]
) -> None:
    import json

    async with owner_engine.begin() as conn:
        tenant = await conn.scalar(
            text("SELECT tenant_id FROM data_sources WHERE id = :i"), {"i": sid}
        )
        version = await conn.scalar(
            text("SELECT coalesce(max(version), 0) + 1 FROM schema_snapshots WHERE source_id = :i"),
            {"i": sid},
        )
        await conn.execute(
            text(
                "INSERT INTO schema_snapshots (id, tenant_id, source_id, version, snapshot) "
                "VALUES (gen_random_uuid(), :t, :s, :v, CAST(:snap AS jsonb))"
            ),
            {"t": tenant, "s": sid, "v": version, "snap": json.dumps({"objects": objects})},
        )


def _tool(desc: str) -> dict[str, Any]:
    return {
        "path": "list_items",
        "kind": "operation",
        "name": "list_items",
        "meta": {"method": "GET", "path": "/items", "desc": desc},
    }


async def test_changed_operation_needs_explicit_reapproval(
    client: AsyncClient, owner_engine: AsyncEngine
) -> None:
    await register(client)
    sid = await _github_source(client)
    other = {"path": "get_item", "kind": "operation", "name": "get_item", "meta": {"method": "GET"}}
    await _snapshot_with(owner_engine, sid, [_tool("v1"), other])
    assert (
        await client.put(
            f"{API}/sources/{sid}/exposure", json={"objects": [{"path": "list_items"}]}
        )
    ).status_code == 200

    await _snapshot_with(owner_engine, sid, [_tool("v2 changed"), other])
    schema = (await client.get(f"{API}/sources/{sid}/schema")).json()
    changed = next(o for o in schema["objects"] if o["path"] == "list_items")
    assert changed["needs_review"] is True

    # Saving something else must not silently re-approve the changed operation.
    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={"objects": [{"path": "list_items"}, {"path": "get_item"}]},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "confirmation_required"

    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={"objects": [{"path": "list_items", "confirm": True}, {"path": "get_item"}]},
    )
    assert resp.status_code == 200
    again = next(o for o in resp.json()["objects"] if o["path"] == "list_items")
    assert again["needs_review"] is False


async def test_save_against_stale_view_is_refused(
    client: AsyncClient, owner_engine: AsyncEngine
) -> None:
    await register(client)
    sid = await _github_source(client)
    await _snapshot_with(owner_engine, sid, [_tool("v1")])
    seen = (await client.get(f"{API}/sources/{sid}/schema")).json()["objects"][0]["fingerprint"]
    await _snapshot_with(owner_engine, sid, [_tool("v2")])
    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={"objects": [{"path": "list_items", "fingerprint": seen}]},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "schema_changed"
