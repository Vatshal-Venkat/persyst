"""The agent loop: model round -> validated tool calls -> model round ... -> answer.

Yields (event, data) pairs that the API streams to the browser as SSE. Persistence goes
through a Recorder so the loop itself has no database code.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.chat.tools import (
    ASK_CLARIFICATION,
    SET_INTERPRETATION,
    AnySource,
    ApiSourceTools,
    SourceTools,
    Toolset,
    parse_arguments,
)
from app.connectors.guards.args import validate_args
from app.connectors.guards.sql_validator import SqlRejected, validate_sql
from app.connectors.results import QueryResult, rows_for_llm
from app.connectors.sdk import ConnectorError, ToolRejected
from app.core.config import Settings
from app.llm.base import (
    ChatMessage,
    LLMProvider,
    RoundComplete,
    TextDelta,
    ToolCall,
    ToolCallsReady,
    Usage,
)

Event = tuple[str, dict[str, Any]]
UI_PREVIEW_ROWS = 100
MAX_SQL_FAILURES = 2


class Recorder(Protocol):
    async def tool_execution(
        self,
        *,
        execution_id: uuid.UUID,
        source: AnySource,
        tool_name: str,
        status: str,
        original_query: str,
        rendered_query: str | None,
        result: QueryResult | None,
        error_code: str | None,
        error_message: str | None,
        duration_ms: int,
    ) -> None: ...

    async def usage(self, *, model: str, usage: Usage) -> None: ...


@dataclass
class Outcome:
    content: str = ""
    status: str = "complete"  # complete | clarify | error
    interpreted_question: str | None = None
    clarify: dict[str, Any] | None = None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    execution_ids: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str | None = None


def _ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


class Agent:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        toolset: Toolset,
        recorder: Recorder,
        settings: Settings,
        safety_identifier: str | None = None,
    ) -> None:
        self.provider = provider
        self.toolset = toolset
        self.recorder = recorder
        self.settings = settings
        self.safety_identifier = safety_identifier
        self.outcome = Outcome()
        self._queries = 0
        self._sql_failures = 0
        self._last_failed = False

    async def run(
        self, system: str, history: list[ChatMessage], question: str
    ) -> AsyncIterator[Event]:
        out = self.outcome
        messages = [ChatMessage("system", system), *history, ChatMessage("user", question)]
        tools = self.toolset.defs()
        texts: list[str] = []

        for round_no in range(self.settings.chat_max_llm_rounds):
            phase = (
                "thinking" if round_no == 0 else ("retrying" if self._last_failed else "verifying")
            )
            yield "step", {"phase": phase}
            started = time.perf_counter()
            calls: list[ToolCall] = []
            round_text: list[str] = []
            replay: list[dict[str, Any]] = []
            async for ev in self.provider.stream(
                messages,
                tools,
                max_output_tokens=self.settings.llm_max_output_tokens,
                safety_identifier=self.safety_identifier,
            ):
                if isinstance(ev, TextDelta):
                    if not round_text:
                        yield "step", {"phase": "writing"}
                    round_text.append(ev.text)
                    yield "delta", {"text": ev.text}
                elif isinstance(ev, ToolCallsReady):
                    calls = ev.calls
                elif isinstance(ev, RoundComplete):
                    out.model = ev.model
                    out.input_tokens += ev.usage.input_tokens
                    out.output_tokens += ev.usage.output_tokens
                    replay = ev.replay
                    await self.recorder.usage(model=ev.model, usage=ev.usage)
            out.timeline.append({"label": "Model", "ms": _ms(started)})
            text = "".join(round_text)
            if text:
                texts.append(text)
            if not calls:
                break

            messages.append(
                ChatMessage(
                    "assistant", content=text or None, tool_calls=calls, provider_items=replay
                )
            )
            self._last_failed = False
            for call in calls:
                result_holder: list[str] = []
                async for event in self._handle(call, result_holder):
                    yield event
                messages.append(ChatMessage("tool", content=result_holder[0], tool_call_id=call.id))
            if out.clarify is not None:
                out.status = "clarify"
                break
        else:
            out.notices.append("Stopped after the maximum number of steps.")
            if not texts:
                texts.append(
                    "I couldn't finish answering within the step limit. "
                    "Try asking a narrower question."
                )
                yield "delta", {"text": texts[-1]}
                out.status = "error"

        out.content = "".join(texts).strip()
        if not out.content and out.clarify is not None:
            out.content = out.clarify["question"]

    # ------------------------------------------------------------ tool handling

    async def _handle(self, call: ToolCall, result: list[str]) -> AsyncIterator[Event]:
        args = parse_arguments(call.arguments)
        out = self.outcome

        if call.name == SET_INTERPRETATION:
            text = str(args.get("question", "")).strip()[:300]
            if text:
                out.interpreted_question = text
                yield "understood_as", {"text": text}
            result.append(json.dumps({"ok": True}))
            return

        if call.name == ASK_CLARIFICATION:
            question = str(args.get("question", "")).strip()[:300]
            raw_options = args.get("options")
            options = (
                [str(o).strip()[:120] for o in raw_options if str(o).strip()][:5]
                if isinstance(raw_options, list)
                else []
            )
            if question and len(options) >= 2:
                out.clarify = {"question": question, "options": options}
                yield "clarify", out.clarify
                result.append(json.dumps({"ok": True, "note": "Shown to the user. Stop now."}))
            else:
                result.append(json.dumps({"error": "Give a question and 2-5 options."}))
            return

        resolved = self.toolset.resolve(call.name)
        if resolved is None:
            result.append(json.dumps({"error": f"Unknown tool {call.name!r}."}))
            return
        source, action = resolved

        if isinstance(source, ApiSourceTools):
            async for event in self._run_tool(source, call.name, action, args, result):
                yield event
            return

        if action == "list_tables":
            yield "step", {"phase": "reading_schema", "source": source.name}
            result.append(source.list_tables())
            return
        if action == "describe_table":
            yield "step", {"phase": "reading_schema", "source": source.name}
            result.append(source.describe_table(str(args.get("table", ""))))
            return
        if action != "run_sql":
            result.append(json.dumps({"error": f"Unknown tool {call.name!r}."}))
            return

        async for event in self._run_sql(source, call.name, str(args.get("sql", "")), result):
            yield event

    async def _run_sql(
        self, source: SourceTools, tool_name: str, sql: str, result: list[str]
    ) -> AsyncIterator[Event]:
        out = self.outcome
        if self._queries >= self.settings.chat_max_tool_calls:
            result.append(
                json.dumps(
                    {"error": "Query limit reached for this question. Answer with what you have."}
                )
            )
            return
        self._queries += 1
        execution_id = uuid.uuid4()
        out.execution_ids.append(str(execution_id))
        base = {
            "execution_id": str(execution_id),
            "source_id": str(source.source_id),
            "source_name": source.name,
        }

        yield "step", {"phase": "checking", "source": source.name}
        started = time.perf_counter()
        try:
            validated = validate_sql(sql, source.policy())
        except SqlRejected as exc:
            self._failure()
            await self.recorder.tool_execution(
                execution_id=execution_id,
                source=source,
                tool_name=tool_name,
                status="rejected",
                original_query=sql,
                rendered_query=None,
                result=None,
                error_code=exc.code,
                error_message=exc.message,
                duration_ms=_ms(started),
            )
            out.timeline.append({"label": f"Check query ({source.name})", "ms": _ms(started)})
            yield "tool_error", {**base, "query": sql, "code": exc.code, "message": exc.message}
            result.append(self._error_for_model(exc.message))
            return

        yield "step", {"phase": "querying", "source": source.name}
        yield "tool_started", {**base, "query": validated.sql}
        try:
            query_result = await source.engine.run_query(source.ctx, validated.sql, source.max_rows)
        except ConnectorError as exc:
            self._failure()
            await self.recorder.tool_execution(
                execution_id=execution_id,
                source=source,
                tool_name=tool_name,
                status="error",
                original_query=sql,
                rendered_query=validated.sql,
                result=None,
                error_code="query_failed",
                error_message=str(exc),
                duration_ms=_ms(started),
            )
            out.timeline.append({"label": f"Query {source.name}", "ms": _ms(started)})
            yield (
                "tool_error",
                {**base, "query": validated.sql, "code": "query_failed", "message": str(exc)},
            )
            result.append(self._error_for_model(str(exc)))
            return

        await self.recorder.tool_execution(
            execution_id=execution_id,
            source=source,
            tool_name=tool_name,
            status="ok",
            original_query=sql,
            rendered_query=validated.sql,
            result=query_result,
            error_code=None,
            error_message=None,
            duration_ms=query_result.duration_ms,
        )
        if str(source.source_id) not in out.source_ids:
            out.source_ids.append(str(source.source_id))
        out.timeline.append({"label": f"Query {source.name}", "ms": _ms(started)})
        yield (
            "tool_result",
            {
                **base,
                "query": validated.sql,
                "columns": [c.model_dump() for c in query_result.columns],
                "rows": query_result.rows[:UI_PREVIEW_ROWS],
                "row_count": len(query_result.rows),
                "truncated": query_result.truncated,
                "duration_ms": query_result.duration_ms,
            },
        )
        result.append(rows_for_llm(query_result))

    async def _run_tool(
        self,
        source: ApiSourceTools,
        tool_name: str,
        action: str,
        args: dict[str, Any],
        result: list[str],
    ) -> AsyncIterator[Event]:
        """REST operations, MCP tools, MongoDB: validate args in code, then let the engine
        run the call (it applies its own scope checks) and record it like a query."""
        out = self.outcome
        spec = source.specs.get(action)
        if spec is None:
            result.append(json.dumps({"error": f"Unknown tool {tool_name!r}."}))
            return
        if self._queries >= self.settings.chat_max_tool_calls:
            result.append(
                json.dumps(
                    {"error": "Query limit reached for this question. Answer with what you have."}
                )
            )
            return
        self._queries += 1
        execution_id = uuid.uuid4()
        out.execution_ids.append(str(execution_id))
        base = {
            "execution_id": str(execution_id),
            "source_id": str(source.source_id),
            "source_name": source.name,
        }
        requested = f"{action} {json.dumps(args, ensure_ascii=False, sort_keys=True)}"[:20000]

        yield "step", {"phase": "checking", "source": source.name}
        started = time.perf_counter()
        try:
            validate_args(args, spec.parameters)
            yield "step", {"phase": "querying", "source": source.name}
            yield "tool_started", {**base, "query": requested}
            run = await source.engine.call_tool(
                source.ctx, action, args, source.exposed, max_rows=source.max_rows
            )
        except ToolRejected as exc:
            self._failure()
            await self.recorder.tool_execution(
                execution_id=execution_id,
                source=source,
                tool_name=tool_name,
                status="rejected",
                original_query=requested,
                rendered_query=None,
                result=None,
                error_code=exc.code,
                error_message=exc.message,
                duration_ms=_ms(started),
            )
            out.timeline.append({"label": f"Check call ({source.name})", "ms": _ms(started)})
            yield (
                "tool_error",
                {**base, "query": requested, "code": exc.code, "message": exc.message},
            )
            result.append(self._error_for_model(exc.message))
            return
        except ConnectorError as exc:
            self._failure()
            await self.recorder.tool_execution(
                execution_id=execution_id,
                source=source,
                tool_name=tool_name,
                status="error",
                original_query=requested,
                rendered_query=None,
                result=None,
                error_code="call_failed",
                error_message=str(exc),
                duration_ms=_ms(started),
            )
            out.timeline.append({"label": f"Call {source.name}", "ms": _ms(started)})
            yield (
                "tool_error",
                {**base, "query": requested, "code": "call_failed", "message": str(exc)},
            )
            result.append(self._error_for_model(str(exc)))
            return

        query_result: QueryResult = run.result
        await self.recorder.tool_execution(
            execution_id=execution_id,
            source=source,
            tool_name=tool_name,
            status="ok",
            original_query=requested,
            rendered_query=run.display_query,
            result=query_result,
            error_code=None,
            error_message=None,
            duration_ms=query_result.duration_ms,
        )
        if str(source.source_id) not in out.source_ids:
            out.source_ids.append(str(source.source_id))
        out.timeline.append({"label": f"Call {source.name}", "ms": _ms(started)})
        yield (
            "tool_result",
            {
                **base,
                "query": run.display_query,
                "columns": [c.model_dump() for c in query_result.columns],
                "rows": query_result.rows[:UI_PREVIEW_ROWS],
                "row_count": len(query_result.rows),
                "truncated": query_result.truncated,
                "duration_ms": query_result.duration_ms,
            },
        )
        result.append(rows_for_llm(query_result))

    def _failure(self) -> None:
        self._sql_failures += 1
        self._last_failed = True

    def _error_for_model(self, message: str) -> str:
        payload: dict[str, Any] = {"error": message}
        if self._sql_failures > MAX_SQL_FAILURES:
            payload["instruction"] = (
                "Stop querying. Tell the user you couldn't get this data and why, briefly."
            )
        return json.dumps(payload)
