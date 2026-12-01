"""Presets can make optional engine fields required (form schema + API enforcement)."""

from __future__ import annotations

from httpx import AsyncClient

from tests.conftest import register

API = "/api/v1"


async def test_required_fields_in_catalog_and_api(client: AsyncClient) -> None:
    await register(client)
    entries = {e["id"]: e for e in (await client.get(f"{API}/catalog")).json()["entries"]}
    assert "token" in entries["github"]["secret_schema"]["required"]
    assert {"username", "password"} <= set(entries["jira"]["secret_schema"]["required"])
    assert "token" in entries["github-mcp"]["secret_schema"]["required"]
    # Custom REST keeps everything optional.
    assert "token" not in entries["custom-rest"]["secret_schema"].get("required", [])

    resp = await client.post(
        f"{API}/sources",
        json={"preset_id": "github", "name": "GH", "config": {}, "secret": {"token": ""}},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["fields"][0]["loc"] == ["body", "secret", "token"]

    resp = await client.post(
        f"{API}/sources",
        json={"preset_id": "github", "name": "GH", "config": {}, "secret": {"token": "ghp_x"}},
    )
    assert resp.status_code == 201, resp.text
    sid = resp.json()["id"]
    resp = await client.put(f"{API}/sources/{sid}/secret", json={"secret": {}})
    assert resp.status_code == 422
