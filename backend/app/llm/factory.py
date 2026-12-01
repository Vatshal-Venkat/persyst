from __future__ import annotations

import structlog

from app.core.config import Settings
from app.llm.base import LLMProvider
from app.llm.demo import DemoProvider
from app.llm.openai_provider import OpenAIProvider
from app.llm.openai_responses import OpenAIResponsesProvider

log = structlog.get_logger(__name__)


def build_provider(settings: Settings) -> LLMProvider | None:
    """None means chat is not configured (the API answers 503 with a clear message)."""
    if settings.llm_provider == "disabled":
        return None
    if settings.llm_provider == "demo":
        log.warning("llm.demo_mode", detail="Answers are canned; not an AI model")
        return DemoProvider()
    if settings.openai_api_key is None or not settings.llm_model_primary:
        log.warning(
            "llm.not_configured", missing="PERSYST_OPENAI_API_KEY / PERSYST_LLM_MODEL_PRIMARY"
        )
        return None
    if settings.openai_api_style == "chat_completions":
        return OpenAIProvider(
            api_key=settings.openai_api_key.get_secret_value(),
            model=settings.llm_model_primary,
            base_url=settings.openai_base_url,
            timeout=settings.llm_request_timeout_seconds,
        )
    log.info(
        "llm.configured",
        provider="openai",
        api="responses",
        model=settings.llm_model_primary,
        reasoning_effort=settings.llm_reasoning_effort,
    )
    return OpenAIResponsesProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        model=settings.llm_model_primary,
        base_url=settings.openai_base_url,
        timeout=settings.llm_request_timeout_seconds,
        reasoning_effort=settings.llm_reasoning_effort,
    )
