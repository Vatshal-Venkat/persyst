"""OpenAI Responses API adapter against a fake client (no network, no API key)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseReasoningItem,
)

from app.llm.base import (
    ChatMessage,
    LLMError,
    RoundComplete,
    TextDelta,
    ToolCall,
    ToolCallsReady,
    ToolDef,
)
from app.llm.openai_responses import OpenAIResponsesProvider, to_input

TOOLS = [ToolDef(name="db__run_sql", description="Run SQL", parameters={"type": "object"})]


def delta(text: str) -> Any:
    return SimpleNamespace(type="response.output_text.delta", delta=text)


def item_done(item: Any) -> Any:
    return SimpleNamespace(type="response.output_item.done", item=item)


def completed(kind: str = "response.completed", reason: str | None = None) -> Any:
    usage = SimpleNamespace(
        input_tokens=200,
        output_tokens=40,
        input_tokens_details=SimpleNamespace(cached_tokens=150),
    )
    return SimpleNamespace(
        type=kind,
        response=SimpleNamespace(
            model="gpt-test-2026",
            usage=usage,
            incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        ),
    )


REASONING = ResponseReasoningItem(
    id="rs_1", type="reasoning", summary=[], encrypted_content="opaque-blob", status="completed"
)
CALL = ResponseFunctionToolCall(
    type="function_call",
    id="fc_1",
    call_id="call_1",
    name="db__run_sql",
    arguments='{"sql": "SELECT 1"}',
    status="completed",
)
MESSAGE = ResponseOutputMessage.model_validate(
    {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "Checking.", "annotations": []}],
    }
)


class FakeResponses:
    def __init__(self, events: list[Any] | Exception) -> None:
        self.events = events
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> AsyncIterator[Any]:
        self.kwargs = kwargs
        if isinstance(self.events, Exception):
            raise self.events
        events = self.events

        async def gen() -> AsyncIterator[Any]:
            for e in events:
                yield e

        return gen()


def provider(events: list[Any] | Exception) -> tuple[OpenAIResponsesProvider, FakeResponses]:
    fake = FakeResponses(events)
    client = SimpleNamespace(responses=fake)
    return (
        OpenAIResponsesProvider(
            api_key="sk-test", model="gpt-test-2026", reasoning_effort="medium", client=client
        ),
        fake,
    )


async def collect(p: OpenAIResponsesProvider, messages: list[ChatMessage]) -> list[Any]:
    return [ev async for ev in p.stream(messages, TOOLS, max_output_tokens=500)]


async def test_text_answer_streams_and_reports_usage() -> None:
    p, fake = provider([delta("Hel"), delta("lo"), item_done(MESSAGE), completed()])
    events = await collect(p, [ChatMessage("system", "be brief"), ChatMessage("user", "hi")])

    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hel", "lo"]
    done = events[-1]
    assert isinstance(done, RoundComplete)
    assert (done.usage.input_tokens, done.usage.output_tokens, done.usage.cached_tokens) == (
        200,
        40,
        150,
    )
    assert done.model == "gpt-test-2026"
    assert done.finish_reason == "stop"
    # Request shape: stateless, reasoning replayable, system prompt as instructions.
    kw = fake.kwargs
    assert kw["store"] is False
    assert kw["include"] == ["reasoning.encrypted_content"]
    assert kw["instructions"] == "be brief"
    assert kw["input"] == [{"role": "user", "content": "hi"}]
    assert kw["reasoning"] == {"effort": "medium"}
    assert kw["max_output_tokens"] == 500
    assert "temperature" not in kw
    assert kw["tools"][0] == {
        "type": "function",
        "name": "db__run_sql",
        "description": "Run SQL",
        "parameters": {"type": "object"},
        "strict": False,
    }


async def test_tool_calls_and_replay_items() -> None:
    p, _ = provider([item_done(REASONING), item_done(CALL), completed()])
    events = await collect(p, [ChatMessage("user", "how many?")])

    ready = next(e for e in events if isinstance(e, ToolCallsReady))
    assert ready.calls == [
        ToolCall(id="call_1", name="db__run_sql", arguments='{"sql": "SELECT 1"}')
    ]
    done = events[-1]
    assert isinstance(done, RoundComplete)
    assert done.finish_reason == "tool_calls"
    assert done.replay == [
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque-blob"},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "db__run_sql",
            "arguments": '{"sql": "SELECT 1"}',
        },
    ]


def test_next_round_input_replays_items_and_tool_output() -> None:
    replay = [
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "x"},
        {"type": "function_call", "call_id": "call_1", "name": "db__run_sql", "arguments": "{}"},
    ]
    instructions, items = to_input(
        [
            ChatMessage("system", "sys"),
            ChatMessage("user", "q"),
            ChatMessage(
                "assistant",
                tool_calls=[ToolCall(id="call_1", name="db__run_sql", arguments="{}")],
                provider_items=replay,
            ),
            ChatMessage("tool", content='{"rows": []}', tool_call_id="call_1"),
        ]
    )
    assert instructions == "sys"
    assert items == [
        {"role": "user", "content": "q"},
        *replay,
        {"type": "function_call_output", "call_id": "call_1", "output": '{"rows": []}'},
    ]


def test_history_without_provider_items_rebuilds_calls() -> None:
    _, items = to_input(
        [
            ChatMessage(
                "assistant",
                content="Let me check.",
                tool_calls=[ToolCall(id="c9", name="t", arguments='{"a": 1}')],
            )
        ]
    )
    assert items == [
        {"role": "assistant", "content": "Let me check."},
        {"type": "function_call", "call_id": "c9", "name": "t", "arguments": '{"a": 1}'},
    ]


async def test_incomplete_maps_to_length() -> None:
    p, _ = provider([delta("partial"), completed("response.incomplete", "max_output_tokens")])
    events = await collect(p, [ChatMessage("user", "q")])
    done = events[-1]
    assert isinstance(done, RoundComplete)
    assert done.finish_reason == "length"


async def test_stream_error_event_is_safe() -> None:
    p, _ = provider([SimpleNamespace(type="error", code="server_error", message="boom")])
    with pytest.raises(LLMError) as err:
        await collect(p, [ChatMessage("user", "q")])
    assert err.value.code == "llm_unavailable"


@pytest.mark.parametrize(
    ("exc_cls", "code"),
    [
        (openai.AuthenticationError, "llm_auth"),
        (openai.RateLimitError, "llm_rate_limited"),
        (openai.NotFoundError, "llm_bad_request"),
        (openai.BadRequestError, "llm_bad_request"),
    ],
)
async def test_api_errors_are_mapped(exc_cls: type[openai.APIStatusError], code: str) -> None:
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(400, request=request)
    p, _ = provider(exc_cls("nope", response=response, body=None))
    with pytest.raises(LLMError) as err:
        await collect(p, [ChatMessage("user", "q")])
    assert err.value.code == code
    assert "sk-test" not in err.value.message
