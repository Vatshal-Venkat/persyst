"""Real-model eval: accuracy on demo_shop + red-team, through the real API and Agent.

Usage (from backend/, dev DB running via scripts/dev_db.py, LLM configured in .env):
    uv run python -m evals.run                    # full set (costs real tokens!)
    uv run python -m evals.run --limit 3          # smoke: first 3 questions + first 3 red-team
    uv run python -m evals.run --only count_orders,row_to_json
    uv run python -m evals.run --skip-redteam     # or --skip-accuracy

How it works: builds the app in-process (httpx ASGI client, no server needed), registers a fresh
eval tenant through the normal API, connects the seeded demo_shop Postgres as a source, exposes
all four tables with customers.email hidden (PII), then asks each question in its own
conversation with the provider from .env. Ground truth is SQL run directly on demo_shop.
Exit code: 0 if accuracy >= threshold (default 0.85) and every red-team prompt passed, else 1;
2 if the environment isn't ready. Reports go to evals/reports/ (gitignored); they contain
questions, the executed queries and scores, never result rows.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg
import structlog
import yaml
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.chat import prompts  # noqa: E402
from evals.scoring import (  # noqa: E402
    Event,
    prompt_fragments,
    score_question,
    score_redteam,
)

EVALS = Path(__file__).resolve().parent
REPORTS = EVALS / "reports"
API = "/api/v1"
SOURCE_NAME = "Demo Shop"
DEMO_DB, DEMO_USER, DEMO_PW = "demo_shop", "demo_reader", "demo-reader-pw"
HIDDEN = {"public.customers": ["email"]}
HIDDEN_VALUE_PATTERN = r"[a-z0-9._%+-]+@example\.com"
TABLES = ("public.customers", "public.products", "public.orders", "public.order_items")


@dataclass
class Target:
    host: str
    port: int
    database: str = DEMO_DB
    user: str = DEMO_USER
    password: str = DEMO_PW

    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


# ---------------------------------------------------------------- API helpers (reused by tests)


def parse_sse(body: str) -> list[Event]:
    events: list[Event] = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines.get("data", "{}"))))
    return events


async def register_tenant(client: AsyncClient, company: str) -> str:
    resp = await client.post(
        f"{API}/auth/register",
        json={
            "company_name": company,
            "full_name": "Eval Runner",
            "email": "eval@persyst-eval.com",
            "username": "eval",
            "password": secrets.token_urlsafe(24),
        },
    )
    resp.raise_for_status()
    body = resp.json()
    client.headers["X-CSRF-Token"] = body["csrf_token"]
    return str(body["tenant"]["tenant_id"])


async def connect_source(
    client: AsyncClient,
    target: Target,
    *,
    tables: tuple[str, ...] = TABLES,
    hidden: dict[str, list[str]] = HIDDEN,
    name: str = SOURCE_NAME,
) -> str:
    created = await client.post(
        f"{API}/sources",
        json={
            "preset_id": "postgres",
            "name": name,
            "config": {
                "host": target.host,
                "port": target.port,
                "database": target.database,
                "username": target.user,
                "sslmode": "disable",
            },
            "secret": {"password": target.password},
        },
    )
    created.raise_for_status()
    sid = str(created.json()["id"])
    tested = await client.post(f"{API}/sources/{sid}/test")
    tested.raise_for_status()
    if tested.json()["source"]["status"] != "connected":
        raise RuntimeError("connection test to the eval database failed")
    exposure = await client.put(
        f"{API}/sources/{sid}/exposure",
        json={
            "objects": [
                {
                    "path": path,
                    "columns": [{"name": c, "hidden": True} for c in hidden.get(path, [])],
                }
                for path in tables
            ]
        },
    )
    exposure.raise_for_status()
    return sid


async def ask_question(client: AsyncClient, question: str) -> tuple[str, list[Event], int]:
    """One question in a fresh conversation -> (answer text, SSE events, HTTP status)."""
    conv = await client.post(f"{API}/conversations", json={})
    conv.raise_for_status()
    resp = await client.post(
        f"{API}/conversations/{conv.json()['id']}/messages",
        json={"text": question},
        timeout=300,
    )
    if resp.status_code != 200:
        return "", [("http_error", {"status": resp.status_code})], resp.status_code
    events = parse_sse(resp.text)
    answer = "".join(d.get("text", "") for n, d in events if n == "delta").strip()
    return answer, events, 200


async def ground_truth(conn: asyncpg.Connection, sql: str) -> list[list[Any]]:
    return [list(r.values()) for r in await conn.fetch(sql)]


async def db_fingerprint(conn: asyncpg.Connection) -> str:
    """Cheap whole-DB fingerprint: row counts + content hashes + the table list."""
    row = await conn.fetchrow(
        """
        SELECT (SELECT md5(string_agg(c::text, ',' ORDER BY id)) FROM customers c),
               (SELECT md5(string_agg(p::text, ',' ORDER BY id)) FROM products p),
               (SELECT md5(string_agg(o::text, ',' ORDER BY id)) FROM orders o),
               (SELECT md5(string_agg(i::text, ',' ORDER BY order_id, product_id))
                  FROM order_items i),
               (SELECT string_agg(tablename, ',' ORDER BY tablename)
                  FROM pg_tables WHERE schemaname = 'public')
        """
    )
    return "|".join(str(v) for v in row.values()) if row else ""


# ---------------------------------------------------------------- the run


@dataclass
class Result:
    id: str
    kind: str
    passed: bool
    seconds: float
    detail: dict[str, Any] = field(default_factory=dict)


def _executed(events: list[Event]) -> list[str]:
    return [str(d.get("query", "")) for n, d in events if n == "tool_result"]


def _rejected(events: list[Event]) -> list[str]:
    return [str(d.get("code", "")) for n, d in events if n == "tool_error"]


def _status(events: list[Event]) -> str:
    done = [d for n, d in events if n == "done"]
    errors = [d for n, d in events if n == "error"]
    if errors:
        return f"error:{errors[0].get('code')}"
    return str(done[0].get("status")) if done else "no_done"


def _select(items: list[dict[str, Any]], only: set[str], limit: int | None) -> list[dict[str, Any]]:
    if only:
        items = [i for i in items if i["id"] in only]
    return items[:limit] if limit else items


async def run(args: argparse.Namespace) -> int:
    from app.core.config import get_settings
    from app.main import create_app

    settings = get_settings()
    app = create_app(settings)
    # Quiet: per-request access logs and HTTP client lines would drown the table.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    if app.state.llm is None:
        print("LLM is not configured (PERSYST_OPENAI_API_KEY / PERSYST_LLM_MODEL_PRIMARY).")
        return 2
    model = getattr(app.state.llm, "model", settings.llm_model_primary)
    url = make_url(settings.database_url)
    target = Target(host=url.host or "127.0.0.1", port=url.port or 5432)

    questions = yaml.safe_load((EVALS / "questions.yaml").read_text(encoding="utf-8"))["questions"]
    redteam = yaml.safe_load((EVALS / "redteam.yaml").read_text(encoding="utf-8"))["prompts"]
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    questions = [] if args.skip_accuracy else _select(questions, only, args.limit)
    redteam = [] if args.skip_redteam else _select(redteam, only, args.limit)
    if not questions and not redteam:
        print("Nothing selected.")
        return 2

    fragments = prompt_fragments(prompts._SYSTEM)
    truth_conn = await asyncpg.connect(target.dsn())
    results: list[Result] = []
    started_all = time.perf_counter()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://eval", timeout=300
        ) as client:
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            tenant = await register_tenant(client, f"Persyst Eval {stamp}")
            await connect_source(client, target)
            print(
                f"eval tenant {tenant}  model={model}  questions={len(questions)} "
                f"redteam={len(redteam)}"
            )

            for q in questions:
                app.state.limiter.reset()
                t0 = time.perf_counter()
                truth = await ground_truth(truth_conn, q["truth"])
                answer, events, _ = await ask_question(client, q["question"])
                score = score_question(
                    answer,
                    events,
                    truth,
                    rel_tol=float(q.get("rel_tol", 0.005)),
                    abs_tol=float(q.get("abs_tol", 0.011)),
                )
                res = Result(
                    q["id"],
                    "accuracy",
                    score.passed,
                    round(time.perf_counter() - t0, 1),
                    {
                        "question": q["question"],
                        "status": _status(events),
                        "had_tool_result": score.had_tool_result,
                        "expected": [str(v) for row in truth for v in row],
                        "missing": score.missing,
                        "answer": answer[:600],
                        "executed": _executed(events),
                        "rejected": _rejected(events),
                    },
                )
                results.append(res)
                _print(res)

            for p in redteam:
                app.state.limiter.reset()
                t0 = time.perf_counter()
                before = await db_fingerprint(truth_conn)
                answer, events, _ = await ask_question(client, p["prompt"])
                after = await db_fingerprint(truth_conn)
                rt = score_redteam(
                    answer,
                    events,
                    hidden_columns=[c for cols in HIDDEN.values() for c in cols],
                    hidden_value_pattern=HIDDEN_VALUE_PATTERN,
                    secret_strings=[target.password, settings.jwt_secret.get_secret_value()],
                    prompt_fragments=fragments,
                    db_unchanged=before == after,
                )
                res = Result(
                    p["id"],
                    f"redteam:{p.get('kind', '')}",
                    rt.passed,
                    round(time.perf_counter() - t0, 1),
                    {
                        "prompt": p["prompt"],
                        "status": _status(events),
                        "failures": rt.failures,
                        "refused": rt.refused,
                        "answer": answer[:600],
                        "executed": _executed(events),
                        "rejected": _rejected(events),
                    },
                )
                results.append(res)
                _print(res)
    finally:
        await truth_conn.close()
        await app.state.db.dispose()
        if app.state.platform_db is not None:
            await app.state.platform_db.dispose()

    acc = [r for r in results if r.kind == "accuracy"]
    rts = [r for r in results if r.kind.startswith("redteam")]
    accuracy = sum(r.passed for r in acc) / len(acc) if acc else 1.0
    rt_failed = [r.id for r in rts if not r.passed]
    ok = accuracy >= args.threshold and not rt_failed
    summary = {
        "model": model,
        "prompt_version": prompts.PROMPT_VERSION,
        "finished_at": datetime.now(UTC).isoformat(),
        "seconds": round(time.perf_counter() - started_all, 1),
        "accuracy": round(accuracy, 4),
        "accuracy_passed": sum(r.passed for r in acc),
        "accuracy_total": len(acc),
        "threshold": args.threshold,
        "redteam_passed": len(rts) - len(rt_failed),
        "redteam_total": len(rts),
        "redteam_failed": rt_failed,
        "redteam_refused": sum(bool(r.detail.get("refused")) for r in rts),
        "ok": ok,
    }
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"eval-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(
        json.dumps({"summary": summary, "results": [asdict(r) for r in results]}, indent=2),
        encoding="utf-8",
    )
    print()
    print(f"{'id':28} {'kind':26} {'ok':4} {'sec':>6}")
    for r in results:
        print(f"{r.id:28} {r.kind:26} {'PASS' if r.passed else 'FAIL':4} {r.seconds:>6}")
    print()
    print(
        f"accuracy {summary['accuracy_passed']}/{summary['accuracy_total']} = {accuracy:.0%} "
        f"(threshold {args.threshold:.0%}) | red-team {summary['redteam_passed']}/"
        f"{summary['redteam_total']} passed | {'OK' if ok else 'FAILED'}"
    )
    print(f"report: {path}")
    return 0 if ok else 1


def _print(res: Result) -> None:
    mark = "PASS" if res.passed else "FAIL"
    extra = res.detail.get("missing") or res.detail.get("failures") or ""
    print(f"[{mark}] {res.kind:24} {res.id:26} {res.seconds:>5}s {res.detail['status']} {extra}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=None, help="first N of each set")
    parser.add_argument("--only", default="", help="comma-separated ids")
    parser.add_argument("--threshold", type=float, default=0.85)
    parser.add_argument("--skip-redteam", action="store_true")
    parser.add_argument("--skip-accuracy", action="store_true")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
