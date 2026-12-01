"""Provider-neutral LLM types. The chat agent only talks to LLMProvider."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text from the model (untrusted)


@dataclass
class ChatMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    # Opaque provider items from the round that produced this assistant message (e.g. OpenAI
    # encrypted reasoning). Only kept in memory within one agent run; never persisted.
    provider_items: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCallsReady:
    calls: list[ToolCall]


@dataclass(frozen=True)
class RoundComplete:
    usage: Usage
    model: str
    finish_reason: str | None = None
    # Provider items to replay with the assistant message in the next round.
    replay: list[dict[str, Any]] = field(default_factory=list)


LLMEvent = TextDelta | ToolCallsReady | RoundComplete


class LLMError(Exception):
    """Provider failure with a user-safe message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLMProvider(Protocol):
    name: str
    model: str

    def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolDef],
        *,
        max_output_tokens: int,
        safety_identifier: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        """One model round: yields text deltas, then (optionally) ToolCallsReady, then
        exactly one RoundComplete."""
        ...
