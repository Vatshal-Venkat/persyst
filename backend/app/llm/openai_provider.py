"""OpenAI provider (Chat Completions with function tools, streamed)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import openai
from openai import AsyncOpenAI

from app.llm.base import (
    ChatMessage,
    LLMError,
    LLMEvent,
    RoundComplete,
    TextDelta,
    ToolCall,
    ToolCallsReady,
    ToolDef,
    Usage,
)


def _to_openai_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content or ""})
        elif m.role == "assistant" and m.tool_calls:
            out.append(
                {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": c.arguments},
                        }
                        for c in m.tool_calls
                    ],
                }
            )
        else:
            out.append({"role": m.role, "content": m.content or ""})
    return out


def _to_openai_tools(tools: list[ToolDef]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
        }
        for t in tools
    ]


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 60.0,
        client: Any = None,
    ) -> None:
        self.model = model
        self._client = client or AsyncOpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout, max_retries=2
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolDef],
        *,
        max_output_tokens: int,
        safety_identifier: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": _to_openai_messages(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_completion_tokens": max_output_tokens,
        }
        if tools:
            kwargs["tools"] = _to_openai_tools(tools)
            kwargs["tool_choice"] = "auto"
        if safety_identifier:
            kwargs["safety_identifier"] = safety_identifier

        try:
            stream = await self._client.chat.completions.create(**kwargs)
            partial: dict[int, dict[str, str]] = {}
            usage = Usage()
            model = self.model
            finish: str | None = None
            async for chunk in stream:
                model = chunk.model or model
                if chunk.usage is not None:
                    details = chunk.usage.prompt_tokens_details
                    usage = Usage(
                        input_tokens=chunk.usage.prompt_tokens or 0,
                        output_tokens=chunk.usage.completion_tokens or 0,
                        cached_tokens=(details.cached_tokens or 0) if details else 0,
                    )
                for choice in chunk.choices:
                    delta = choice.delta
                    if delta.content:
                        yield TextDelta(delta.content)
                    for tc in delta.tool_calls or []:
                        slot = partial.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function is not None:
                            if tc.function.name:
                                slot["name"] += tc.function.name
                            if tc.function.arguments:
                                slot["arguments"] += tc.function.arguments
                    if choice.finish_reason:
                        finish = choice.finish_reason
        except openai.AuthenticationError:
            raise LLMError("llm_auth", "The AI provider rejected our credentials.") from None
        except openai.RateLimitError:
            raise LLMError(
                "llm_rate_limited", "The AI provider is busy. Try again shortly."
            ) from None
        except openai.APITimeoutError:
            raise LLMError("llm_timeout", "The AI provider took too long to respond.") from None
        except openai.BadRequestError as exc:
            raise LLMError(
                "llm_bad_request", f"The AI provider rejected the request: {exc.message}"
            ) from None
        except openai.APIError:
            raise LLMError("llm_unavailable", "The AI provider is unavailable right now.") from None

        if partial:
            yield ToolCallsReady(
                [
                    ToolCall(id=s["id"] or f"call_{i}", name=s["name"], arguments=s["arguments"])
                    for i, s in sorted(partial.items())
                ]
            )
        yield RoundComplete(usage=usage, model=model, finish_reason=finish)
