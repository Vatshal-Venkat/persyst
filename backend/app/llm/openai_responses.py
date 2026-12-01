"""OpenAI provider over the Responses API (streamed, function tools).

Current OpenAI models (GPT-6.x) only support tool calling through the Responses API.
We call it statelessly: `store=False`, and each round's output items (encrypted reasoning +
function calls) are replayed in the next round's input so the model keeps its reasoning
across tool calls without OpenAI storing the conversation.
"""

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


def to_input(messages: list[ChatMessage]) -> tuple[str | None, list[dict[str, Any]]]:
    """Split our messages into (instructions, input items)."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            instructions.append(m.content or "")
        elif m.role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": m.tool_call_id,
                    "output": m.content or "",
                }
            )
        elif m.role == "assistant" and m.provider_items:
            # Exact output items from the previous round (reasoning, message, function calls).
            items.extend(m.provider_items)
        elif m.role == "assistant":
            if m.content:
                items.append({"role": "assistant", "content": m.content})
            for call in m.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                )
        else:
            items.append({"role": m.role, "content": m.content or ""})
    return ("\n\n".join(instructions) or None), items


def to_tools(tools: list[ToolDef]) -> list[dict[str, Any]]:
    # strict=False: our schemas use optional params/defaults that strict mode rejects. Every
    # argument is validated in code anyway (the model is untrusted).
    return [
        {
            "type": "function",
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters,
            "strict": False,
        }
        for t in tools
    ]


def _replayable(item: Any) -> dict[str, Any] | None:
    """Turn an output item into an input item for the next round."""
    data: dict[str, Any] = item.model_dump(exclude_none=True, by_alias=True)
    kind = data.get("type")
    if kind == "function_call":
        return {
            "type": "function_call",
            "call_id": data["call_id"],
            "name": data["name"],
            "arguments": data.get("arguments", ""),
        }
    if kind == "reasoning":
        # Only useful with encrypted_content (we don't store responses server-side).
        if not data.get("encrypted_content"):
            return None
        return {
            "type": "reasoning",
            "id": data["id"],
            "summary": data.get("summary", []),
            "encrypted_content": data["encrypted_content"],
        }
    if kind == "message":
        text = "".join(
            part.get("text", "")
            for part in data.get("content", [])
            if part.get("type") == "output_text"
        )
        return {"role": "assistant", "content": text} if text else None
    return None


class OpenAIResponsesProvider:
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 60.0,
        reasoning_effort: str | None = None,
        client: Any = None,
    ) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort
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
        instructions, items = to_input(messages)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "input": items,
            "stream": True,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "max_output_tokens": max_output_tokens,
        }
        if instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = to_tools(tools)
            kwargs["tool_choice"] = "auto"
        if self.reasoning_effort:
            kwargs["reasoning"] = {"effort": self.reasoning_effort}
        if safety_identifier:
            kwargs["safety_identifier"] = safety_identifier

        calls: list[ToolCall] = []
        replay: list[dict[str, Any]] = []
        usage = Usage()
        model = self.model
        finish: str | None = None
        try:
            stream = await self._client.responses.create(**kwargs)
            async for event in stream:
                kind = getattr(event, "type", "")
                if kind == "response.output_text.delta":
                    if event.delta:
                        yield TextDelta(event.delta)
                elif kind == "response.output_item.done":
                    item = event.item
                    if getattr(item, "type", None) == "function_call":
                        calls.append(
                            ToolCall(id=item.call_id, name=item.name, arguments=item.arguments)
                        )
                    replayed = _replayable(item)
                    if replayed is not None:
                        replay.append(replayed)
                elif kind in ("response.completed", "response.incomplete"):
                    response = event.response
                    model = response.model or model
                    if response.usage is not None:
                        details = response.usage.input_tokens_details
                        usage = Usage(
                            input_tokens=response.usage.input_tokens or 0,
                            output_tokens=response.usage.output_tokens or 0,
                            cached_tokens=(details.cached_tokens or 0) if details else 0,
                        )
                    if kind == "response.incomplete":
                        reason = (
                            response.incomplete_details.reason
                            if response.incomplete_details
                            else None
                        )
                        finish = "length" if reason == "max_output_tokens" else (reason or "stop")
                    else:
                        finish = "tool_calls" if calls else "stop"
                elif kind == "response.failed":
                    error = getattr(event.response, "error", None)
                    code = getattr(error, "code", None) or "failed"
                    raise LLMError("llm_unavailable", f"The AI provider failed ({code}).")
                elif kind == "error":
                    raise LLMError(
                        "llm_unavailable",
                        f"The AI provider reported an error ({event.code or 'unknown'}).",
                    )
        except openai.AuthenticationError:
            raise LLMError("llm_auth", "The AI provider rejected our credentials.") from None
        except openai.PermissionDeniedError:
            raise LLMError(
                "llm_auth", "The AI provider refused access to this model for our key."
            ) from None
        except openai.NotFoundError:
            raise LLMError(
                "llm_bad_request",
                f"The AI provider doesn't know the model '{self.model}'.",
            ) from None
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

        if calls:
            yield ToolCallsReady(calls)
        yield RoundComplete(usage=usage, model=model, finish_reason=finish, replay=replay)
