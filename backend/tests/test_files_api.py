"""CSV/Excel upload sources end to end: API, schema/exposure, chat, and isolation."""

# ruff: noqa: ASYNC240  (attack SQL strings; tmp-dir checks in tests)

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.llm.scripted import Round
from tests.conftest import STRONG_PASSWORD, login, make_client, register, use_csrf
from tests.test_chat import ask, install, new_conversation, of

API = "/api/v1"
SALES_CSV = (
    "Region,Amount,Order Date,Note\n"
    'EU,120.5,2026-10-02,"=HYPERLINK(""http://evil"",""x"")"\n'
    "APAC,80,2026-10-05,ok\n"
    "EU,10,2026-10-07,ok\n"
)


@pytest.fixture(autouse=True)
def storage(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "files"
    monkeypatch.setattr(settings, "files_storage_dir", str(root))
    return root


async def create_files_source(client: AsyncClient, name: str = "Sales files") -> str:
    resp = await client.post(
        f"{API}/sources",
        json={"preset_id": "file-upload", "name": name, "config": {}, "secret": {}},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def upload(
    client: AsyncClient, sid: str, filename: str, content: bytes, ctype: str = "text/csv"
) -> Any:
    return await client.post(
        f"{API}/sources/{sid}/files", files={"file": (filename, content, ctype)}
    )


def xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Targets"
    ws.append(["Region", "Target"])
    ws.append(["EU", 100])
    ws.append(["APAC", 90])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- happy path


async def test_upload_schema_exposure_and_chat(app: Any, client: AsyncClient) -> None:
    await register(client)
    sid = await create_files_source(client)

    resp = await upload(client, sid, "Q3 Sales.csv", SALES_CSV.encode())
    assert resp.status_code == 201, resp.text
    (table,) = resp.json()
    assert table["table_name"] == "q3_sales" and table["path"] == "main.q3_sales"
    assert table["rows"] == 3
    assert [c["name"] for c in table["columns"]] == ["region", "amount", "order_date", "note"]

    resp = await upload(
        client,
        sid,
        "targets.xlsx",
        xlsx_bytes(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert resp.status_code == 201, resp.text
    assert [(t["table_name"], t["sheet"]) for t in resp.json()] == [("targets", "Targets")]

    # Same filename again: a new, unique table name.
    resp = await upload(client, sid, "Q3 Sales.csv", SALES_CSV.encode())
    assert resp.json()[0]["table_name"] == "q3_sales_2"

    files = (await client.get(f"{API}/sources/{sid}/files")).json()
    assert sorted(f["table_name"] for f in files) == ["q3_sales", "q3_sales_2", "targets"]

    source = (await client.get(f"{API}/sources/{sid}")).json()
    assert source["status"] == "connected"
    schema = (await client.get(f"{API}/sources/{sid}/schema")).json()
    objects = {o["path"]: o for o in schema["objects"]}
    assert set(objects) == {"main.q3_sales", "main.q3_sales_2", "main.targets"}
    assert objects["main.q3_sales"]["row_estimate"] == 3
    assert objects["main.q3_sales"]["source_description"] == "Uploaded from Q3 Sales.csv"

    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={
            "objects": [
                {"path": "main.q3_sales", "columns": [{"name": "note", "hidden": True}]},
                {"path": "main.targets"},
            ]
        },
    )
    assert resp.status_code == 200, resp.text

    tool = "sales_files__run_sql"
    provider = install(
        app,
        [
            Round(
                calls=[
                    (
                        tool,
                        {
                            "sql": "SELECT s.region, sum(s.amount) AS revenue, max(t.target) AS "
                            "target FROM q3_sales s JOIN targets t ON t.region = s.region "
                            "GROUP BY s.region ORDER BY s.region"
                        },
                    )
                ]
            ),
            Round(calls=[(tool, {"sql": "SELECT note FROM q3_sales"})]),
            Round(text="EU 130.5, APAC 80."),
        ],
    )
    status, events = await ask(client, await new_conversation(client), "Revenue by region?")
    assert status == 200
    result = of(events, "tool_result")[0]
    assert [c["name"] for c in result["columns"]] == ["region", "revenue", "target"]
    assert result["rows"] == [["APAC", 80.0, 90], ["EU", 130.5, 100]]
    assert of(events, "tool_error")[0]["code"] == "unknown_column"  # hidden column
    system = provider.requests[0].messages[0].content or ""
    assert "main.q3_sales" in system and "note" not in system
    assert "q3_sales_2" not in system  # not exposed
    assert of(events, "done")[0]["status"] == "complete"


async def test_delete_removes_table_storage_and_exposure(
    client: AsyncClient, storage: Path
) -> None:
    await register(client)
    sid = await create_files_source(client)
    (table,) = (await upload(client, sid, "sales.csv", SALES_CSV.encode())).json()
    await client.put(f"{API}/sources/{sid}/exposure", json={"objects": [{"path": "main.sales"}]})
    assert list(storage.rglob("sales.parquet"))

    resp = await client.delete(f"{API}/sources/{sid}/files/{table['id']}")
    assert resp.status_code == 204
    assert not list(storage.rglob("*.parquet"))
    assert (await client.get(f"{API}/sources/{sid}/files")).json() == []
    schema = (await client.get(f"{API}/sources/{sid}/schema")).json()
    assert schema["objects"] == [] and schema["stale_exposures"] == []

    # Re-uploading the same name doesn't silently re-expose it.
    await upload(client, sid, "sales.csv", SALES_CSV.encode())
    schema = (await client.get(f"{API}/sources/{sid}/schema")).json()
    assert [o["exposed"] for o in schema["objects"]] == [False]
    assert (await client.delete(f"{API}/sources/{sid}/files/{table['id']}")).status_code == 404


async def test_deleting_the_source_removes_its_files(client: AsyncClient, storage: Path) -> None:
    await register(client)
    sid = await create_files_source(client)
    other = await create_files_source(client, name="Other files")
    await upload(client, sid, "sales.csv", SALES_CSV.encode())
    await upload(client, other, "sales.csv", SALES_CSV.encode())
    assert len(list(storage.rglob("*.parquet"))) == 2

    assert (await client.delete(f"{API}/sources/{sid}")).status_code == 204
    remaining = list(storage.rglob("*.parquet"))
    assert len(remaining) == 1
    assert sid not in str(remaining[0])


async def test_upload_is_audited(client: AsyncClient, owner_engine: AsyncEngine) -> None:
    await register(client)
    sid = await create_files_source(client)
    await upload(client, sid, "sales.csv", SALES_CSV.encode())
    async with owner_engine.connect() as conn:
        actions = list(await conn.scalars(text("SELECT action FROM audit_events")))
        details = await conn.scalar(
            text("SELECT details FROM audit_events WHERE action = 'source.file_uploaded'")
        )
    assert "source.file_uploaded" in actions
    assert details["tables"] == ["sales"] and "EU" not in json.dumps(details)


# ---------------------------------------------------------------- rejected uploads


async def test_bad_uploads_are_rejected(
    client: AsyncClient, settings: Settings, storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await register(client)
    sid = await create_files_source(client)

    resp = await upload(client, sid, "evil.exe", b"MZ\x90\x00binary")
    assert resp.status_code == 415
    resp = await upload(client, sid, "zip.csv", b"PK\x03\x04not really csv")
    assert resp.status_code == 415
    resp = await upload(client, sid, "fake.xlsx", b"a,b\n1,2\n")
    assert resp.status_code == 415
    resp = await upload(client, sid, "empty.csv", b"")
    assert resp.status_code == 422

    monkeypatch.setattr(settings, "files_max_upload_mb", 1)
    big = b"a,b\n" + b"1,2\n" * 300_000  # ~1.2 MB
    resp = await upload(client, sid, "big.csv", big)
    assert resp.status_code == 413 and resp.json()["error"]["code"] == "too_large"

    assert (await client.get(f"{API}/sources/{sid}/files")).json() == []
    assert not list(storage.rglob("*.parquet"))
    assert not [p for p in storage.rglob("*") if p.is_file()]  # staging cleaned up


async def test_path_traversal_filenames_are_harmless(client: AsyncClient, storage: Path) -> None:
    await register(client)
    sid = await create_files_source(client)
    for name in ("../../../evil.csv", "..\\..\\evil.csv", "/etc/cron.d/x.csv", "C:\\x\\..\\y.csv"):
        resp = await upload(client, sid, name, SALES_CSV.encode())
        assert resp.status_code == 201, resp.text
        assert "/" not in resp.json()[0]["filename"] and "\\" not in resp.json()[0]["filename"]
    names = {f["table_name"] for f in (await client.get(f"{API}/sources/{sid}/files")).json()}
    assert names == {"evil", "evil_2", "x", "y"}
    tenant_dirs = [p for p in storage.iterdir()]
    assert len(tenant_dirs) == 1  # everything stayed under <root>/<tenant>/<source>/
    for path in storage.rglob("*.parquet"):
        assert path.parent.parent.parent == storage
    assert not (storage.parent / "evil.csv").exists()


async def test_only_file_sources_take_uploads(client: AsyncClient) -> None:
    await register(client)
    pg = await client.post(
        f"{API}/sources",
        json={
            "preset_id": "postgres",
            "name": "PG",
            "config": {"host": "db.example.com", "database": "x", "username": "u"},
            "secret": {"password": "pw-123456"},
        },
    )
    assert pg.status_code == 201, pg.text
    resp = await upload(client, pg.json()["id"], "a.csv", SALES_CSV.encode())
    assert resp.status_code == 409


# ---------------------------------------------------------------- access control & isolation


async def test_members_cannot_manage_files(app: Any, client: AsyncClient) -> None:
    tenant_id = (await register(client))["tenant"]["tenant_id"]
    sid = await create_files_source(client)
    (table,) = (await upload(client, sid, "sales.csv", SALES_CSV.encode())).json()
    await client.post(
        f"{API}/users",
        json={
            "username": "bob",
            "email": "bob@acme.com",
            "full_name": "Bob",
            "temporary_password": STRONG_PASSWORD,
        },
    )
    async with make_client(app) as member:
        resp = await login(member, tenant_id, "bob")
        await member.post(
            f"{API}/auth/password/change",
            json={"current_password": STRONG_PASSWORD, "new_password": "a-fresh-passphrase-22"},
        )
        use_csrf(member, resp.json())
        assert (await upload(member, sid, "x.csv", SALES_CSV.encode())).status_code == 403
        assert (await member.get(f"{API}/sources/{sid}/files")).status_code == 403
        resp = await member.delete(f"{API}/sources/{sid}/files/{table['id']}")
        assert resp.status_code == 403


async def test_csrf_required_for_upload(client: AsyncClient) -> None:
    await register(client)
    sid = await create_files_source(client)
    del client.headers["X-CSRF-Token"]
    resp = await upload(client, sid, "sales.csv", SALES_CSV.encode())
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "csrf_failed"


async def test_tenants_cannot_touch_each_others_files(app: Any, client: AsyncClient) -> None:
    await register(client)
    sid = await create_files_source(client)
    (table,) = (await upload(client, sid, "payroll.csv", b"name,salary\nZed,999\n")).json()

    async with make_client(app) as other:
        await register(other, company="Globex", username="gina")
        assert (await other.get(f"{API}/sources/{sid}/files")).status_code == 404
        assert (await upload(other, sid, "x.csv", SALES_CSV.encode())).status_code == 404
        resp = await other.delete(f"{API}/sources/{sid}/files/{table['id']}")
        assert resp.status_code == 404
        assert (
            await other.put(
                f"{API}/sources/{sid}/exposure", json={"objects": [{"path": "main.payroll"}]}
            )
        ).status_code == 404

        # Their own upload source can't reach our table, even by name or path.
        own = await create_files_source(other)
        await upload(other, own, "mine.csv", b"a\n1\n")
        await other.put(f"{API}/sources/{own}/exposure", json={"objects": [{"path": "main.mine"}]})
        install(
            app,
            [
                Round(calls=[("sales_files__run_sql", {"sql": "SELECT * FROM payroll"})]),
                Round(
                    calls=[
                        (
                            "sales_files__run_sql",
                            {"sql": "SELECT * FROM read_parquet('../*/*/payroll.parquet')"},
                        )
                    ]
                ),
                Round(text="No access."),
            ],
        )
        _, events = await ask(other, await new_conversation(other), "Show payroll")
        assert [e["code"] for e in of(events, "tool_error")] == [
            "table_not_allowed",
            "table_function",
        ]
        assert of(events, "tool_result") == []
        assert "999" not in json.dumps(events)

    # Our file is untouched.
    assert len((await client.get(f"{API}/sources/{sid}/files")).json()) == 1
