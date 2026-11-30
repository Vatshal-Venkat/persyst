"""OpenAI adapter against a fake client (no network, no API key)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import openai
import pytest
from openai.types.chat import ChatCompletionChunk

from app.llm.base import (
    ChatMessage,
    LLMError,
    RoundComplete,
    TextDelta,
    ToolCall,
    ToolCallsReady,
    ToolDef,
)
from app.llm.openai_provider import OpenAIProvider


def chunk(**delta: Any) -> ChatCompletionChunk:
    finish = delta.pop("finish_reason", None)
    return ChatCompletionChunk.model_validate(
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model-2026",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
    )


def usage_chunk() -> ChatCompletionChunk:
    return ChatCompletionChunk.model_validate(
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model-2026",
            "choices": [],
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "total_tokens": 150,
                "prompt_tokens_details": {"cached_tokens": 100},
            },
        }
    )


class FakeCompletions:
    def __init__(self, chunks: list[ChatCompletionChunk] | Exception) -> None:
        self.chunks = chunks
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> AsyncIterator[ChatCompletionChunk]:
        self.kwargs = kwargs
        if isinstance(self.chunks, Exception):
            raise self.chunks
        chunks = self.chunks

        async def gen() -> AsyncIterator[ChatCompletionChunk]:
            for c in chunks:
                yield c

        return gen()


class FakeClient:
    def __init__(self, completions: FakeCompletions) -> None:
        self.chat = type("Chat", (), {"completions": completions})()


async def collect(provider: OpenAIProvider, **kw: Any) -> list[Any]:
    return [
        e
        async for e in provider.stream(
            [ChatMessage("system", "s"), ChatMessage("user", "q")],
            [ToolDef("db__run_sql", "run", {"type": "object", "properties": {}})],
            max_output_tokens=500,
            **kw,
        )
    ]


async def test_streams_text_and_assembles_tool_calls() -> None:
    completions = FakeCompletions(
        [
            chunk(role="assistant", content="Let me "),
            chunk(content="check."),
            chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_a",
                        "type": "function",
                        "function": {"name": "db__run_sql", "arguments": '{"sql": "SEL'},
                    }
                ]
            ),
            chunk(tool_calls=[{"index": 0, "function": {"arguments": 'ECT 1"}'}}]),
            chunk(
                tool_calls=[
                    {
                        "index": 1,
                        "id": "call_b",
                        "type": "function",
                        "function": {"name": "set_interpretation", "arguments": "{}"},
                    }
                ]
            ),
            chunk(finish_reason="tool_calls"),
            usage_chunk(),
        ]
    )
    provider = OpenAIProvider(api_key="k", model="test-model-2026", client=FakeClient(completions))
    events = await collect(provider, safety_identifier="abc123")

    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Let me ", "check."]
    calls = next(e for e in events if isinstance(e, ToolCallsReady)).calls
    assert calls == [
        ToolCall(id="call_a", name="db__run_sql", arguments='{"sql": "SELECT 1"}'),
        ToolCall(id="call_b", name="set_interpretation", arguments="{}"),
    ]
    done = events[-1]
    assert isinstance(done, RoundComplete)
    assert done.usage.input_tokens == 120 and done.usage.output_tokens == 30
    assert done.usage.cached_tokens == 100 and done.finish_reason == "tool_calls"

    sent = completions.kwargs
    assert sent["model"] == "test-model-2026" and sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["max_completion_tokens"] == 500
    assert sent["safety_identifier"] == "abc123"
    assert sent["tools"][0]["function"]["name"] == "db__run_sql"


async def test_message_conversion_includes_tool_round_trip() -> None:
    completions = FakeCompletions([chunk(content="ok"), usage_chunk()])
    provider = OpenAIProvider(api_key="k", model="m", client=FakeClient(completions))
    call = ToolCall(id="call_1", name="db__run_sql", arguments='{"sql":"SELECT 1"}')
    msgs = [
        ChatMessage("system", "s"),
        ChatMessage("user", "q"),
        ChatMessage("assistant", None, tool_calls=[call]),
        ChatMessage("tool", '{"rows":[[1]]}', tool_call_id="call_1"),
    ]
    _ = [e async for e in provider.stream(msgs, [], max_output_tokens=10)]
    sent = completions.kwargs["messages"]
    assert sent[2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "db__run_sql", "arguments": '{"sql":"SELECT 1"}'},
            }
        ],
    }
    assert sent[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"rows":[[1]]}'}
    assert "tools" not in completions.kwargs


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (
            openai.AuthenticationError(
                "bad key",
                response=httpx.Response(401, request=httpx.Request("POST", "http://x")),
                body=None,
            ),
            "llm_auth",
        ),
        (
            openai.RateLimitError(
                "slow down",
                response=httpx.Response(429, request=httpx.Request("POST", "http://x")),
                body=None,
            ),
            "llm_rate_limited",
        ),
        (openai.APITimeoutError(request=httpx.Request("POST", "http://x")), "llm_timeout"),
    ],
)
async def test_errors_map_to_safe_codes(exc: Exception, code: str) -> None:
    provider = OpenAIProvider(api_key="k", model="m", client=FakeClient(FakeCompletions(exc)))
    with pytest.raises(LLMError) as info:
        await collect(provider)
    assert info.value.code == code
