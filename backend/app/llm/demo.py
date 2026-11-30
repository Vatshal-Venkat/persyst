"""Demo provider for local development without an LLM key (PERSYST_LLM_PROVIDER=demo).

It is NOT an AI: it counts the rows of the first exposed table through the normal tool path
(so the real validator, read-only execution, encryption, SSE and UI all run), then streams a
short, clearly labelled answer. Refused in production by Settings validation.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator

from app.llm.base import (
    ChatMessage,
    LLMEvent,
    RoundComplete,
    TextDelta,
    ToolCall,
    ToolCallsReady,
    ToolDef,
    Usage,
)

_TABLE = re.compile(r"^- (\S+) \(", re.MULTILINE)


class DemoProvider:
    name = "demo"
    model = "demo"

    def __init__(self, delay: float = 0.35) -> None:
        self.delay = delay

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolDef],
        *,
        max_output_tokens: int,
        safety_identifier: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        # Messages after the latest user question belong to this turn.
        last_user = max(i for i, m in enumerate(messages) if m.role == "user")
        turn = messages[last_user + 1 :]
        question = messages[last_user].content or ""
        system = messages[0].content or ""
        run_sql = next((t.name for t in tools if t.name.endswith("__run_sql")), None)
        table_match = _TABLE.search(system)
        usage = Usage(input_tokens=len(system) // 4, output_tokens=40)

        if not turn and run_sql and table_match:
            await asyncio.sleep(self.delay)
            table = table_match.group(1)
            yield ToolCallsReady(
                [
                    ToolCall(
                        id="demo_1",
                        name="set_interpretation",
                        arguments=json.dumps({"question": f"Demo: row count of {table}"}),
                    ),
                    ToolCall(
                        id="demo_2",
                        name=run_sql,
                        # Stands in for model output, which is untrusted and validated anyway.
                        arguments=json.dumps({"sql": f"SELECT count(*) AS row_count FROM {table}"}),  # noqa: S608
                    ),
                ]
            )
            yield RoundComplete(usage=usage, model=self.model, finish_reason="tool_calls")
            return

        count = "unknown"
        table = table_match.group(1) if table_match else "your data"
        for m in reversed(turn):
            if m.role == "tool" and m.content and '"rows"' in m.content:
                rows = json.loads(m.content).get("rows") or [[None]]
                count = str(rows[0][0])
                break
        text = (
            f"**Demo mode** — no AI model is configured, so I can't really answer "
            f"“{question[:120]}”. To show the full flow, I counted the rows in `{table}`: "
            f"**{count}**.\n\nSet `PERSYST_OPENAI_API_KEY` and `PERSYST_LLM_MODEL_PRIMARY` "
            "for real answers."
        )
        await asyncio.sleep(self.delay)
        for word in text.split(" "):
            yield TextDelta(word + " ")
            await asyncio.sleep(0.025)
        yield RoundComplete(usage=usage, model=self.model, finish_reason="stop")
