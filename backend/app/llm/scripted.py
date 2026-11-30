"""Deterministic provider for tests: replays scripted rounds and records what it was sent."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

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


@dataclass
class Round:
    text: str = ""
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=100, output_tokens=20))


@dataclass
class SentRequest:
    messages: list[ChatMessage]
    tools: list[ToolDef]


class ScriptedProvider:
    name = "scripted"

    def __init__(
        self,
        rounds: list[Round] | Callable[[int, list[ChatMessage]], Round],
        model: str = "scripted-model",
    ) -> None:
        self.model = model
        self._rounds = rounds
        self.requests: list[SentRequest] = []

    def _next(self, messages: list[ChatMessage]) -> Round:
        index = len(self.requests) - 1
        if callable(self._rounds):
            return self._rounds(index, messages)
        if index < len(self._rounds):
            return self._rounds[index]
        return Round(text="(script exhausted)")

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolDef],
        *,
        max_output_tokens: int,
        safety_identifier: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        self.requests.append(SentRequest(messages=list(messages), tools=list(tools)))
        rnd = self._next(messages)
        for word in rnd.text.split(" ") if rnd.text else []:
            yield TextDelta(word + " ")
        if rnd.calls:
            yield ToolCallsReady(
                [
                    ToolCall(
                        id=f"call_{len(self.requests)}_{i}", name=name, arguments=json.dumps(args)
                    )
                    for i, (name, args) in enumerate(rnd.calls)
                ]
            )
        yield RoundComplete(usage=rnd.usage, model=self.model, finish_reason="stop")
