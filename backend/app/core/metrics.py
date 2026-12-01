"""A tiny in-process Prometheus-style metrics registry (no extra dependency).

Exposed at GET /api/v1/metrics only when PERSYST_METRICS_ENABLED=true; restrict it at the load
balancer as well. Labels are deliberately low-cardinality and never tenant-revealing: route
*templates* (not paths), engine keys, statuses and validator codes. Never pass tenant ids/names,
queries, hosts or result values as label values (CLAUDE.md invariants 9-10).

Per-process: with several API tasks, Prometheus scrapes each task and sums.
"""

from __future__ import annotations

import re
import threading
import time
from bisect import bisect_left
from collections.abc import Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

LabelValues = tuple[str, ...]
_SAFE = re.compile(r"[^A-Za-z0-9_.:/{}\-]")
DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


def _clean(value: object) -> str:
    """Label values are short and restricted to a safe charset (defence in depth)."""
    return _SAFE.sub("_", str(value))[:64]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _Metric:
    kind = "untyped"

    def __init__(self, name: str, help_text: str, labels: Iterable[str]) -> None:
        self.name = name
        self.help = help_text
        self.labels = tuple(labels)
        self._lock = threading.Lock()

    def _key(self, labels: dict[str, object]) -> LabelValues:
        if set(labels) != set(self.labels):
            raise ValueError(f"{self.name}: expected labels {self.labels}, got {sorted(labels)}")
        return tuple(_clean(labels[n]) for n in self.labels)

    def _fmt(self, key: LabelValues, extra: tuple[tuple[str, str], ...] = ()) -> str:
        pairs = [*zip(self.labels, key, strict=True), *extra]
        if not pairs:
            return ""
        return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in pairs) + "}"

    def render(self) -> list[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]


class Counter(_Metric):
    kind = "counter"

    def __init__(self, name: str, help_text: str, labels: Iterable[str] = ()) -> None:
        super().__init__(name, help_text, labels)
        self.values: dict[LabelValues, float] = {}

    def inc(self, amount: float = 1.0, **labels: object) -> None:
        key = self._key(labels)
        with self._lock:
            self.values[key] = self.values.get(key, 0.0) + amount

    def get(self, **labels: object) -> float:
        return self.values.get(self._key(labels), 0.0)

    def render(self) -> list[str]:
        lines = super().render()
        with self._lock:
            for key, value in sorted(self.values.items()):
                lines.append(f"{self.name}{self._fmt(key)} {value:g}")
        return lines


class Histogram(_Metric):
    kind = "histogram"

    def __init__(
        self,
        name: str,
        help_text: str,
        labels: Iterable[str] = (),
        buckets: tuple[float, ...] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(name, help_text, labels)
        self.buckets = buckets
        self.series: dict[LabelValues, tuple[list[int], list[float]]] = {}

    def observe(self, value: float, **labels: object) -> None:
        key = self._key(labels)
        with self._lock:
            counts, totals = self.series.setdefault(key, ([0] * (len(self.buckets) + 1), [0.0]))
            counts[bisect_left(self.buckets, value)] += 1
            totals[0] += value

    def count(self, **labels: object) -> int:
        series = self.series.get(self._key(labels))
        return sum(series[0]) if series else 0

    def render(self) -> list[str]:
        lines = super().render()
        with self._lock:
            for key, (counts, totals) in sorted(self.series.items()):
                running = 0
                for bound, n in zip(self.buckets, counts, strict=False):
                    running += n
                    lines.append(
                        f"{self.name}_bucket{self._fmt(key, (('le', f'{bound:g}'),))} {running}"
                    )
                running += counts[-1]
                lines.append(f"{self.name}_bucket{self._fmt(key, (('le', '+Inf'),))} {running}")
                lines.append(f"{self.name}_sum{self._fmt(key)} {totals[0]:g}")
                lines.append(f"{self.name}_count{self._fmt(key)} {running}")
        return lines


class Registry:
    def __init__(self) -> None:
        self.http_requests = Counter(
            "persyst_http_requests_total",
            "HTTP requests by method, route template and status code.",
            ("method", "route", "status"),
        )
        self.http_latency = Histogram(
            "persyst_http_request_duration_seconds",
            "HTTP request latency by method and route template (streams: until the body ends).",
            ("method", "route"),
        )
        self.chat_turns = Counter(
            "persyst_chat_turns_total",
            "Finished chat turns by final status (complete, clarify, refused, error).",
            ("status",),
        )
        self.tool_executions = Counter(
            "persyst_tool_executions_total",
            "Tool executions against customer systems by engine and status (ok, rejected, error).",
            ("engine", "status"),
        )
        self.tool_rejections = Counter(
            "persyst_tool_rejections_total",
            "Tool calls blocked by a validator before anything was sent, by engine and code.",
            ("engine", "code"),
        )
        self.tool_latency = Histogram(
            "persyst_tool_execution_duration_seconds",
            "Tool execution latency by engine.",
            ("engine",),
        )
        self.llm_tokens = Counter(
            "persyst_llm_tokens_total",
            "LLM tokens by model and direction (input, output, cached).",
            ("model", "direction"),
        )
        self.connector_tests = Counter(
            "persyst_connector_tests_total",
            "Connector connection tests by engine and outcome (ok, failed).",
            ("engine", "outcome"),
        )
        self.started = time.time()

    def all(self) -> list[_Metric]:
        return [v for v in vars(self).values() if isinstance(v, _Metric)]

    def render(self) -> str:
        lines = [
            "# HELP persyst_process_start_time_seconds Process start time (unix seconds).",
            "# TYPE persyst_process_start_time_seconds gauge",
            f"persyst_process_start_time_seconds {self.started:.0f}",
        ]
        for metric in self.all():
            lines.extend(metric.render())
        return "\n".join(lines) + "\n"


METRICS = Registry()


def reset() -> None:
    """Tests only."""
    global METRICS
    fresh = Registry()
    METRICS.__dict__.update(fresh.__dict__)


# ---------------------------------------------------------------- hooks (called from services)


def chat_turn(status: str) -> None:
    METRICS.chat_turns.inc(status=status)


def tool_execution(engine: str, status: str, error_code: str | None, duration_ms: int) -> None:
    METRICS.tool_executions.inc(engine=engine, status=status)
    METRICS.tool_latency.observe(max(duration_ms, 0) / 1000, engine=engine)
    if status == "rejected":
        METRICS.tool_rejections.inc(engine=engine, code=error_code or "unknown")


def llm_tokens(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> None:
    METRICS.llm_tokens.inc(input_tokens, model=model, direction="input")
    METRICS.llm_tokens.inc(output_tokens, model=model, direction="output")
    if cached_tokens:
        METRICS.llm_tokens.inc(cached_tokens, model=model, direction="cached")


def connector_test(engine: str, ok: bool) -> None:
    METRICS.connector_tests.inc(engine=engine, outcome="ok" if ok else "failed")


# ---------------------------------------------------------------- HTTP middleware


class MetricsMiddleware:
    """Counts requests and latency by route *template* (e.g. /api/v1/sources/{source_id})."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {"code": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope.get("method", "")
            METRICS.http_requests.inc(method=method, route=template, status=status["code"])
            METRICS.http_latency.observe(
                time.perf_counter() - started, method=method, route=template
            )
