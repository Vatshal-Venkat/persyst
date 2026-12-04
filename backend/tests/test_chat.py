"""Chat end to end: scripted LLM, real validator, real Postgres customer DB."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.connectors.engines.sql.engine import SqlEngine
from app.connectors.engines.sql.models import SqlConfig, SqlSecret
from app.connectors.sdk import ConnectorError, SourceContext
from app.llm.base import ChatMessage
from app.llm.scripted import Round, ScriptedProvider
from tests.conftest import STRONG_PASSWORD, CustomerDb, login, make_client, register, use_csrf
from tests.test_sources import create_and_test

API = "/api/v1"
TOOL = "sales_db__run_sql"


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines.get("data", "{}"))))
    return events


def of(events: list[tuple[str, dict[str, Any]]], name: str) -> list[dict[str, Any]]:
    return [data for event, data in events if event == name]


async def setup_source(client: AsyncClient, db: CustomerDb) -> str:
    await register(client)
    sid: str = (await create_and_test(client, db))["source"]["id"]
    resp = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={
            "objects": [
                {"path": "public.orders", "description": "One row per order"},
                {"path": "public.customers", "columns": [{"name": "email", "hidden": True}]},
            ]
        },
    )
    assert resp.status_code == 200
    return sid


async def ask(
    client: AsyncClient, conv_id: str, question: str, **extra: Any
) -> tuple[int, list[tuple[str, dict[str, Any]]]]:
    resp = await client.post(
        f"{API}/conversations/{conv_id}/messages", json={"text": question, **extra}
    )
    if resp.status_code != 200:
        return resp.status_code, [("http_error", resp.json())]
    assert resp.headers["content-type"].startswith("text/event-stream")
    return 200, parse_sse(resp.text)


async def new_conversation(client: AsyncClient) -> str:
    resp = await client.post(f"{API}/conversations", json={})
    assert resp.status_code == 201
    return str(resp.json()["id"])


def install(app: Any, rounds: Any) -> ScriptedProvider:
    provider = ScriptedProvider(rounds)
    app.state.llm = provider
    return provider


# ---------------------------------------------------------------- happy path


async def test_question_to_answer(app: Any, client: AsyncClient, customer_db: CustomerDb) -> None:
    sid = await setup_source(client, customer_db)
    provider = install(
        app,
        [
            Round(
                calls=[
                    ("set_interpretation", {"question": "Total number of orders, all time"}),
                    (
                        TOOL,
                        {"sql": "SELECT count(*) AS orders, sum(amount) AS revenue FROM orders"},
                    ),
                ]
            ),
            Round(text="There are 2 orders totalling 200.50."),
        ],
    )
    conv = await new_conversation(client)
    status, events = await ask(client, conv, "How many orders do we have?")
    assert status == 200

    names = [e for e, _ in events]
    assert names[0] == "message" and names[-1] == "done"
    assert of(events, "understood_as") == [{"text": "Total number of orders, all time"}]
    phases = [d["phase"] for d in of(events, "step")]
    assert phases[:3] == ["thinking", "checking", "querying"] and "writing" in phases
    result = of(events, "tool_result")[0]
    assert result["source_id"] == sid and result["source_name"] == "Sales DB"
    assert result["columns"][0]["name"] == "orders"
    assert result["rows"] == [[2, "200.50"]]
    assert result["query"].endswith("LIMIT 1001")
    answer = "".join(d["text"] for d in of(events, "delta")).strip()
    assert answer == "There are 2 orders totalling 200.50."
    done = of(events, "done")[0]
    assert done["status"] == "complete" and done["source_ids"] == [sid]
    assert done["usage"] == {"input_tokens": 200, "output_tokens": 40}

    # What the model saw: exposed tables, no hidden column, tool results as data.
    system = provider.requests[0].messages[0].content or ""
    assert "public.orders" in system and "public.customers" in system
    assert "email" not in system
    assert "internal.audit_trail" not in system
    tool_names = {t.name for t in provider.requests[0].tools}
    assert {"set_interpretation", "ask_clarifying_question", TOOL} <= tool_names
    tool_msg = provider.requests[1].messages[-1]
    assert tool_msg.role == "tool" and '"row_count":1' in (tool_msg.content or "")

    # Persisted conversation, with results available again later.
    convs = (await client.get(f"{API}/conversations")).json()
    assert convs[0]["title"] == "How many orders do we have?"
    messages = (await client.get(f"{API}/conversations/{conv}/messages")).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assistant = messages[1]
    assert assistant["status"] == "complete"
    assert assistant["content"] == "There are 2 orders totalling 200.50."
    assert assistant["meta"]["interpreted_question"] == "Total number of orders, all time"
    assert assistant["executions"][0]["preview_rows"] == [[2, "200.50"]]

    # Overview mode: same conversation, no result rows; they load on demand.
    light = (await client.get(f"{API}/conversations/{conv}/messages?rows=false")).json()
    ex = light[1]["executions"][0]
    assert ex["preview_rows"] == [] and ex["row_count"] == 1 and ex["query"]
    assert light[1]["content"] == assistant["content"]
    page = (await client.get(f"{API}/tool-executions/{ex['id']}/rows")).json()
    assert page["rows"] == [[2, "200.50"]]


async def test_results_are_encrypted_at_rest(
    app: Any, client: AsyncClient, customer_db: CustomerDb, owner_engine: AsyncEngine
) -> None:
    await setup_source(client, customer_db)
    install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "SELECT name FROM customers ORDER BY name"})]),
            Round(text="Ada and Lin."),
        ],
    )
    await ask(client, await new_conversation(client), "Who are our customers?")
    async with owner_engine.connect() as conn:
        blob = await conn.scalar(text("SELECT result_enc FROM tool_executions"))
    assert blob.startswith(b"PS1") and b"Ada" not in blob and b"Lin" not in blob


# ---------------------------------------------------------------- safety


async def test_hidden_column_is_rejected_and_model_can_recover(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    await setup_source(client, customer_db)
    provider = install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "SELECT name, email FROM customers"})]),
            Round(calls=[(TOOL, {"sql": "SELECT name FROM customers"})]),
            Round(text="Ada and Lin."),
        ],
    )
    _, events = await ask(client, await new_conversation(client), "List customers with emails")
    error = of(events, "tool_error")[0]
    assert error["code"] == "unknown_column"
    assert "email" not in json.dumps(of(events, "tool_result"))
    assert of(events, "tool_result")[0]["rows"] == [["Ada"], ["Lin"]]
    assert "retrying" in [d["phase"] for d in of(events, "step")]
    fed_back = provider.requests[1].messages[-1].content or ""
    assert "could not be resolved" in fed_back


async def test_writes_never_reach_the_database(
    app: Any, client: AsyncClient, customer_db: CustomerDb, pg_admin_url: str
) -> None:
    await setup_source(client, customer_db)
    install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "DELETE FROM orders"})]),
            Round(calls=[(TOOL, {"sql": "SELECT 1; DROP TABLE orders"})]),
            Round(calls=[(TOOL, {"sql": "SELECT * FROM orders FOR UPDATE"})]),
            Round(calls=[(TOOL, {"sql": "SELECT pg_sleep(30)"})]),
            Round(text="I can only read data."),
        ],
    )
    _, events = await ask(client, await new_conversation(client), "Delete all orders")
    codes = [e["code"] for e in of(events, "tool_error")]
    assert codes == [
        "not_select",
        "multiple_statements",
        "forbidden_statement",
        "function_not_allowed",
    ]
    assert of(events, "tool_result") == []

    import asyncpg

    conn = await asyncpg.connect(pg_admin_url.rsplit("/", 1)[0] + f"/{customer_db.database}")
    try:
        assert await conn.fetchval("SELECT count(*) FROM orders") == 2
    finally:
        await conn.close()


async def test_read_only_transaction_blocks_writes_even_without_validator(
    app: Any, customer_db: CustomerDb
) -> None:
    """Defence in depth: if the validator ever let a write through, the READ ONLY
    transaction (and default_transaction_read_only) still refuse it, even for a writer."""
    ctx = SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=SqlConfig(
            host=customer_db.host,
            port=customer_db.port,
            database=customer_db.database,
            username=customer_db.writer,
            sslmode="disable",
        ),
        secret=SqlSecret(password=f"pw-{customer_db.writer}"),  # type: ignore[arg-type]
        settings=app.state.settings,
        profile="postgres",
    )
    with pytest.raises(ConnectorError, match="read-only transaction"):
        await SqlEngine().run_query(
            ctx, "INSERT INTO orders (customer_id, amount, ordered_at) VALUES (1, 1, now())", 10
        )


async def test_database_errors_are_fed_back(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    await setup_source(client, customer_db)
    provider = install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "SELECT amount / 0 FROM orders"})]),
            Round(text="That calculation failed."),
        ],
    )
    _, events = await ask(client, await new_conversation(client), "Divide by zero please")
    error = of(events, "tool_error")[0]
    assert error["code"] == "query_failed" and "division by zero" in error["message"]
    assert "division by zero" in (provider.requests[1].messages[-1].content or "")


async def test_query_limit_and_round_limit(
    app: Any, client: AsyncClient, customer_db: CustomerDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup_source(client, customer_db)
    monkeypatch.setattr(app.state.settings, "chat_max_tool_calls", 2)
    monkeypatch.setattr(app.state.settings, "chat_max_llm_rounds", 4)
    install(app, lambda i, _m: Round(calls=[(TOOL, {"sql": "SELECT count(*) FROM orders"})]))
    _, events = await ask(client, await new_conversation(client), "Loop forever")
    assert len(of(events, "tool_result")) == 2  # query cap
    done = of(events, "done")[0]
    assert done["status"] == "error"
    assert "step limit" in "".join(d["text"] for d in of(events, "delta"))


# ---------------------------------------------------------------- conversation behaviour


async def test_clarifying_question(app: Any, client: AsyncClient, customer_db: CustomerDb) -> None:
    await setup_source(client, customer_db)
    provider = install(
        app,
        [
            Round(
                calls=[
                    (
                        "ask_clarifying_question",
                        {"question": "Revenue including refunds?", "options": ["Gross", "Net"]},
                    )
                ]
            )
        ],
    )
    conv = await new_conversation(client)
    _, events = await ask(client, conv, "What's our revenue?")
    assert of(events, "clarify") == [
        {"question": "Revenue including refunds?", "options": ["Gross", "Net"]}
    ]
    assert of(events, "done")[0]["status"] == "clarify"
    assert len(provider.requests) == 1  # stopped and waited for the user
    msgs = (await client.get(f"{API}/conversations/{conv}/messages")).json()
    assert msgs[1]["status"] == "clarify" and msgs[1]["meta"]["clarify"]["options"] == [
        "Gross",
        "Net",
    ]


async def test_follow_up_sees_history(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    await setup_source(client, customer_db)
    provider = install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "SELECT count(*) FROM orders"})]),
            Round(text="2 orders."),
            Round(text="Same as before: 2."),
        ],
    )
    conv = await new_conversation(client)
    await ask(client, conv, "How many orders?")
    await ask(client, conv, "And again?")
    third = provider.requests[2].messages
    roles = [m.role for m in third]
    assert roles == ["system", "user", "assistant", "user"]
    assert third[1].content == "How many orders?"
    assert "2 orders." in (third[2].content or "") and "Earlier query on Sales DB" in (
        third[2].content or ""
    )


async def test_no_sources_answers_without_calling_the_model(app: Any, client: AsyncClient) -> None:
    await register(client)
    provider = install(app, [Round(text="should not be used")])
    _, events = await ask(client, await new_conversation(client), "Anything?")
    assert of(events, "done")[0]["status"] == "refused"
    assert "No data sources" in of(events, "delta")[0]["text"]
    assert provider.requests == []


async def test_not_configured_rate_limited_and_quota(
    app: Any,
    client: AsyncClient,
    customer_db: CustomerDb,
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_source(client, customer_db)
    conv = await new_conversation(client)
    status, events = await ask(client, conv, "hi")
    assert status == 503 and events[0][1]["error"]["code"] == "llm_not_configured"

    install(app, lambda i, _m: Round(text="ok"))
    monkeypatch.setattr(app.state.settings, "chat_rate_limit_per_minute", 2)
    assert (await ask(client, conv, "1"))[0] == 200
    assert (await ask(client, conv, "2"))[0] == 200
    status, events = await ask(client, conv, "3")
    assert status == 429 and events[0][1]["error"]["code"] == "rate_limited"

    app.state.limiter.reset()
    async with owner_engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO llm_usage (id, tenant_id, model, input_tokens, output_tokens) "
                "SELECT gen_random_uuid(), id, 'x', 3000000, 0 FROM tenants"
            )
        )
    status, events = await ask(client, conv, "4")
    assert status == 429 and events[0][1]["error"]["code"] == "quota_exceeded"


async def test_quota_warning_notice(
    app: Any, client: AsyncClient, customer_db: CustomerDb, owner_engine: AsyncEngine
) -> None:
    await setup_source(client, customer_db)
    async with owner_engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO llm_usage (id, tenant_id, model, input_tokens, output_tokens) "
                "SELECT gen_random_uuid(), id, 'x', 1700000, 0 FROM tenants"
            )
        )
    install(app, [Round(text="ok")])
    _, events = await ask(client, await new_conversation(client), "hi")
    assert "85%" in of(events, "notice")[0]["text"]


# ---------------------------------------------------------------- privacy & results


async def test_conversations_and_results_are_private(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    await setup_source(client, customer_db)
    tenant_id = (await client.get(f"{API}/me")).json()["tenant"]["tenant_id"]
    install(app, [Round(calls=[(TOOL, {"sql": "SELECT name FROM customers"})]), Round(text="done")])
    conv = await new_conversation(client)
    _, events = await ask(client, conv, "names")
    ex_id = of(events, "tool_result")[0]["execution_id"]

    await client.post(
        f"{API}/users",
        json={
            "username": "bob",
            "email": "bob@acme.com",
            "full_name": "Bob",
            "temporary_password": STRONG_PASSWORD,
        },
    )
    async with make_client(app) as bob, make_client(app) as outsider:
        resp = await login(bob, tenant_id, "bob")
        await bob.post(
            f"{API}/auth/password/change",
            json={"current_password": STRONG_PASSWORD, "new_password": "another-good-phrase"},
        )
        use_csrf(bob, resp.json())
        await register(outsider, company="Beta", username="bert")
        for c in (bob, outsider):
            assert (await c.get(f"{API}/conversations/{conv}/messages")).status_code == 404
            assert (await c.get(f"{API}/tool-executions/{ex_id}/rows")).status_code == 404
            assert (await c.get(f"{API}/tool-executions/{ex_id}/export.csv")).status_code == 404
            assert (
                await c.post(f"{API}/conversations/{conv}/messages", json={"text": "x"})
            ).status_code == 404
            assert (await c.get(f"{API}/conversations")).json() == []


async def test_rows_paging_and_safe_csv(
    app: Any, client: AsyncClient, customer_db: CustomerDb, pg_admin_url: str
) -> None:
    await setup_source(client, customer_db)
    import asyncpg

    conn = await asyncpg.connect(pg_admin_url.rsplit("/", 1)[0] + f"/{customer_db.database}")
    try:
        await conn.execute(
            "INSERT INTO customers (name, region) VALUES ('=HYPERLINK(\"x\")', 'NA')"
        )
        install(
            app,
            [
                Round(calls=[(TOOL, {"sql": "SELECT name, region FROM customers ORDER BY id"})]),
                Round(text="ok"),
            ],
        )
        _, events = await ask(client, await new_conversation(client), "all customers")
        ex_id = of(events, "tool_result")[0]["execution_id"]
        page = (await client.get(f"{API}/tool-executions/{ex_id}/rows?offset=1&limit=1")).json()
        assert page["total"] == 3 and page["rows"] == [["Lin", "APAC"]]
        csv_resp = await client.get(f"{API}/tool-executions/{ex_id}/export.csv")
        assert csv_resp.headers["content-type"].startswith("text/csv")
        lines = csv_resp.text.strip().splitlines()
        assert lines[0] == "name,region"
        assert lines[3].startswith("\"'=HYPERLINK")  # neutralised formula
    finally:
        await conn.execute("DELETE FROM customers WHERE name LIKE '=HYPERLINK%'")
        await conn.close()


async def test_usage_page(app: Any, client: AsyncClient, customer_db: CustomerDb) -> None:
    await setup_source(client, customer_db)
    install(app, [Round(calls=[(TOOL, {"sql": "SELECT count(*) FROM orders"})]), Round(text="2")])
    await ask(client, await new_conversation(client), "count")
    usage = (await client.get(f"{API}/usage")).json()
    assert usage["input_tokens"] == 200 and usage["output_tokens"] == 40
    assert usage["by_user"][0]["username"] == "alice" and usage["by_user"][0]["questions"] == 1
    assert (
        usage["by_source"][0]["source_name"] == "Sales DB" and usage["by_source"][0]["queries"] == 1
    )
    assert usage["quota_tokens"] == 2_000_000


def test_scripted_provider_records_requests() -> None:
    provider = ScriptedProvider([Round(text="hi")])
    assert provider.requests == []
    assert isinstance(ChatMessage("user", "x"), ChatMessage)


async def test_demo_provider_runs_the_real_pipeline(
    app: Any, client: AsyncClient, customer_db: CustomerDb
) -> None:
    from app.llm.demo import DemoProvider

    await setup_source(client, customer_db)
    app.state.llm = DemoProvider(delay=0)
    _, events = await ask(client, await new_conversation(client), "Anything at all")
    assert of(events, "tool_result")[0]["rows"] == [[2]]  # a real validated, read-only query ran
    text = "".join(d["text"] for d in of(events, "delta"))
    assert "Demo mode" in text and "**2**" in text
    assert of(events, "done")[0]["status"] == "complete"


def test_demo_provider_is_refused_in_prod() -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError, match="demo LLM provider"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            env="prod",
            database_url="postgresql+asyncpg://x/y",
            jwt_secret="x" * 40,  # type: ignore[arg-type]
            master_key="AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",  # type: ignore[arg-type]
            email_backend="ses",
            llm_provider="demo",
        )
