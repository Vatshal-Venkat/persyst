"""Small load test: auth/me, catalog, sources list and concurrent demo-mode chat turns.

Start a local API with the demo LLM provider and a relaxed chat rate limit, then run this
(from backend/, dev DB running via scripts/dev_db.py):

    # terminal 1 (PowerShell syntax; in bash use VAR=value prefixes)
    $env:PERSYST_LLM_PROVIDER="demo"; $env:PERSYST_CHAT_RATE_LIMIT_PER_MINUTE="100000"
    uv run uvicorn app.main:create_app --factory --port 8077 --workers 1

    # terminal 2
    uv run python scripts/load_test.py --base-url http://127.0.0.1:8077 --requests 200 \
        --concurrency 20 --chat-turns 40 --chat-concurrency 10

Or `--in-process` to drive the app through an ASGI transport in this process (no server; it
forces the demo provider and lifts the chat rate limit itself; numbers exclude network/uvicorn).

It registers a fresh tenant, connects the seeded demo_shop DB (host/port from .env) and exposes
its tables, then runs each phase and prints count / errors / p50 / p95 / max per endpoint.
Never point this at production: it creates a tenant and sources.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from evals.run import Target, connect_source, parse_sse, register_tenant  # noqa: E402

API = "/api/v1"


@dataclass
class Stats:
    name: str
    latencies: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)

    def add(self, seconds: float, error: str | None) -> None:
        self.latencies.append(seconds)
        if error:
            self.errors[error] = self.errors.get(error, 0) + 1

    def row(self, wall: float) -> str:
        lat = sorted(self.latencies)
        if not lat:
            return f"{self.name:22} no requests"

        def pct(p: float) -> float:
            return lat[min(len(lat) - 1, round(p * (len(lat) - 1)))] * 1000

        errs = sum(self.errors.values())
        detail = ", ".join(f"{k}x{v}" for k, v in self.errors.items())
        return (
            f"{self.name:22} n={len(lat):5} err={errs:4} rps={len(lat) / wall:7.1f} "
            f"p50={pct(0.5):8.1f}ms p95={pct(0.95):8.1f}ms max={lat[-1] * 1000:8.1f}ms "
            f"mean={statistics.mean(lat) * 1000:8.1f}ms {detail}"
        )


async def phase(
    name: str, total: int, concurrency: int, call: Callable[[], Awaitable[str | None]]
) -> tuple[Stats, float]:
    stats = Stats(name)
    queue: asyncio.Queue[int] = asyncio.Queue()
    for i in range(total):
        queue.put_nowait(i)

    async def worker() -> None:
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            t0 = time.perf_counter()
            try:
                error = await call()
            except Exception as exc:  # network errors count as errors, never crash the run
                error = type(exc).__name__
            stats.add(time.perf_counter() - t0, error)

    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return stats, time.perf_counter() - started


def get(client: httpx.AsyncClient, path: str) -> Callable[[], Awaitable[str | None]]:
    async def call() -> str | None:
        resp = await client.get(API + path)
        return None if resp.status_code == 200 else f"http_{resp.status_code}"

    return call


def chat(client: httpx.AsyncClient) -> Callable[[], Awaitable[str | None]]:
    async def call() -> str | None:
        conv = await client.post(f"{API}/conversations", json={})
        if conv.status_code != 201:
            return f"conv_http_{conv.status_code}"
        resp = await client.post(
            f"{API}/conversations/{conv.json()['id']}/messages",
            json={"text": "How many rows are there?"},
            timeout=120,
        )
        if resp.status_code != 200:
            return f"http_{resp.status_code}"
        events = parse_sse(resp.text)
        names = [n for n, _ in events]
        if "error" in names:
            return "sse_error"
        if "tool_result" not in names or names[-1] != "done":
            return "incomplete"
        return None

    return call


async def run(args: argparse.Namespace) -> int:
    from sqlalchemy.engine import make_url

    if args.in_process:
        os.environ["PERSYST_LLM_PROVIDER"] = "demo"
        os.environ["PERSYST_CHAT_RATE_LIMIT_PER_MINUTE"] = "100000"
    from app.core.config import get_settings

    settings = get_settings()
    url = make_url(settings.database_url)
    target = Target(host=url.host or "127.0.0.1", port=url.port or 5432)

    app = None
    if args.in_process:
        import logging

        import structlog

        from app.main import create_app

        app = create_app(settings)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
        transport: httpx.AsyncBaseTransport = httpx.ASGITransport(app=app)
        base_url = "http://loadtest"
    else:
        transport = httpx.AsyncHTTPTransport()
        base_url = args.base_url

    limits = httpx.Limits(max_connections=max(args.concurrency, args.chat_concurrency) + 5)
    async with httpx.AsyncClient(
        transport=transport, base_url=base_url, timeout=60, limits=limits
    ) as client:
        if (await client.get(f"{API}/readyz")).status_code != 200:
            print("API not ready (is the server running and the DB up?)")
            return 2
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        tenant = await register_tenant(client, f"Persyst Load {stamp}")
        await connect_source(client, target, name="Load Shop")
        mode = "in-process" if app else base_url
        print(f"tenant {tenant} | target {mode}")
        print(
            f"phases: GET x{args.requests} @ {args.concurrency} concurrent each; "
            f"chat x{args.chat_turns} @ {args.chat_concurrency} concurrent\n"
        )
        results = []
        for name, path in (
            ("GET /me", "/me"),
            ("GET /catalog", "/catalog"),
            ("GET /sources", "/sources"),
        ):
            results.append(await phase(name, args.requests, args.concurrency, get(client, path)))
        results.append(
            await phase("chat turn (demo)", args.chat_turns, args.chat_concurrency, chat(client))
        )
    if app is not None:
        await app.state.db.dispose()
        if app.state.platform_db is not None:
            await app.state.platform_db.dispose()

    failed = 0
    for stats, wall in results:
        print(stats.row(wall))
        failed += sum(stats.errors.values())
    print(f"\ntotal errors: {failed}")
    return 0 if failed == 0 else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Persyst load test (demo provider).")
    parser.add_argument("--base-url", default="http://127.0.0.1:8077")
    parser.add_argument("--in-process", action="store_true", help="drive the app via ASGI")
    parser.add_argument("--requests", type=int, default=200, help="per GET endpoint")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--chat-turns", type=int, default=40)
    parser.add_argument("--chat-concurrency", type=int, default=10)
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
