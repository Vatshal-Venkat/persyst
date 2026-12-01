from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from app.connectors.catalog import PresetError, catalog, load_presets, presets
from tests.conftest import register


def test_all_presets_load_and_validate() -> None:
    loaded = presets()
    assert {"postgres", "mysql", "supabase", "other-sql", "jira", "custom-mcp"} <= set(loaded)


def test_catalog_entries() -> None:
    entries = {e.id: e for e in catalog()}
    pg = entries["postgres"]
    assert pg.status == "available"
    assert pg.config_schema and pg.config_schema["properties"]["port"]["default"] == 5432
    assert pg.secret_schema and "password" in pg.secret_schema["properties"]
    mysql = entries["mysql"]
    assert mysql.config_schema and "schemas" not in mysql.config_schema["properties"]
    assert mysql.config_schema["properties"]["port"]["default"] == 3306
    salesforce = entries["salesforce"]
    assert salesforce.status == "coming_soon" and salesforce.config_schema is None
    for beta in ("confluence", "slack", "hubspot", "notion"):
        assert entries[beta].status == "beta" and entries[beta].config_schema is not None
    assert {"postgres", "mysql", "mssql"} <= set(entries["other-sql"].profile_choices)
    # Schemas never contain secret values or defaults for secrets.
    assert "default" not in pg.secret_schema["properties"]["password"]


@pytest.mark.parametrize(
    "yaml_text",
    [
        "id: x1\nname: X\ncategory: databases\nengine: nope\n",
        "id: x2\nname: X\ncategory: databases\nengine: sql\nprofile: oracle-ish\n",
        "id: x3\nname: X\ncategory: databases\nengine: sql\nprofile: postgres\ndefaults: {bogus: 1}\n",
        "id: x4\nname: X\ncategory: databases\nengine: sql\n",
        "id: BAD ID\nname: X\ncategory: databases\nengine: sql\nprofile: postgres\n",
    ],
)
def test_invalid_presets_fail_fast(tmp_path: Path, yaml_text: str) -> None:
    (tmp_path / "p.yaml").write_text(yaml_text)
    with pytest.raises(PresetError):
        load_presets(tmp_path)


def test_duplicate_preset_ids_rejected(tmp_path: Path) -> None:
    item = "- {id: dup, name: X, category: saas, engine: rest, status: coming_soon}\n"
    (tmp_path / "a.yaml").write_text(item * 2)
    with pytest.raises(PresetError):
        load_presets(tmp_path)


async def test_catalog_endpoint(client: AsyncClient, app: Any) -> None:
    assert (await client.get("/api/v1/catalog")).status_code == 401
    await register(client)
    body = (await client.get("/api/v1/catalog")).json()
    assert body["egress_ips"] == ["203.0.113.10"]
    ids = [e["id"] for e in body["entries"]]
    assert "postgres" in ids and "custom-rest" in ids
