"""Readiness + the opt-in Prometheus endpoint: route templates only, nothing tenant-revealing."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from app.core import metrics
from app.core.metrics import Counter, Histogram, Registry
from app.llm.scripted import Round
from tests.conftest import CustomerDb
from tests.test_chat import TOOL, ask, install, new_conversation, setup_source

API = "/api/v1"


def test_registry_renders_prometheus_text() -> None:
    c = Counter("x_total", "help", ("engine",))
    c.inc(engine="sql")
    c.inc(2, engine="sql")
    assert c.get(engine="sql") == 3
    h = Histogram("lat_seconds", "help", ("route",), buckets=(0.1, 1.0))
    h.observe(0.05, route="/a")
    h.observe(5, route="/a")
    text = "\n".join(c.render() + h.render())
    assert 'x_total{engine="sql"} 3' in text
    assert 'lat_seconds_bucket{route="/a",le="0.1"} 1' in text
    assert 'lat_seconds_bucket{route="/a",le="+Inf"} 2' in text
    assert 'lat_seconds_count{route="/a"} 2' in text
    with pytest.raises(ValueError):
        c.inc(tenant="acme")  # unknown labels are refused
    # label values are sanitised and capped
    c.inc(engine='a"b\nc' + "x" * 200)
    assert all(len(line) < 200 for line in c.render())
    assert "# TYPE" in Registry().render()


async def test_readyz_reports_db_and_llm_flag(app: Any, client: AsyncClient) -> None:
    body = (await client.get(f"{API}/readyz")).json()
    assert body == {"status": "degraded", "database": "up", "llm": "not_configured"}
    install(app, [])
    body = (await client.get(f"{API}/readyz")).json()
    assert body["status"] == "up" and body["llm"] == "configured"


async def test_metrics_disabled_by_default(app: Any, client: AsyncClient) -> None:
    assert app.state.settings.metrics_enabled is False
    assert (await client.get(f"{API}/metrics")).status_code == 404


async def test_metrics_cover_requests_chat_tools_tokens_and_tests(
    app: Any, client: AsyncClient, customer_db: CustomerDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics.reset()
    monkeypatch.setattr(app.state.settings, "metrics_enabled", True)
    sid = await setup_source(client, customer_db)
    install(
        app,
        [
            Round(calls=[(TOOL, {"sql": "SELECT email FROM customers"})]),  # hidden column
            Round(calls=[(TOOL, {"sql": "SELECT count(*) FROM orders"})]),
            Round(text="There are 2 orders."),
        ],
    )
    conv = await new_conversation(client)
    status, _ = await ask(client, conv, "How many orders?")
    assert status == 200
    await client.get(f"{API}/sources/{sid}")

    resp = await client.get(f"{API}/metrics")
    assert resp.status_code == 200
    text = resp.text
    m = metrics.METRICS
    assert m.chat_turns.get(status="complete") == 1
    assert m.tool_executions.get(engine="sql", status="ok") == 1
    assert m.tool_executions.get(engine="sql", status="rejected") == 1
    assert sum(m.tool_rejections.values.values()) == 1
    assert m.connector_tests.get(engine="sql", outcome="ok") == 1
    assert any(k[1] == "input" and v > 0 for k, v in m.llm_tokens.values.items())
    # Route templates, not concrete paths; nothing tenant- or data-revealing.
    assert 'route="/sources/{source_id}"' in text
    assert sid not in text and conv not in text
    for leak in ("Acme", "acme", "orders", "SELECT", "Sales DB", "email", "ada@x.com"):
        assert leak not in text, leak
