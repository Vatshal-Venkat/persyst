"""Chat orchestration: preflight checks, tool building, streaming, persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.chat.agent import Agent, Outcome
from app.chat.models import Conversation, LlmUsage, Message, ToolExecution
from app.chat.prompts import PROMPT_VERSION, system_prompt
from app.chat.tools import (
    AnySource,
    ApiSourceTools,
    ExposedObject,
    SourceTools,
    Toolset,
    VisibleColumn,
    slugify,
)
from app.connectors import catalog
from app.connectors.engines import get_engine
from app.connectors.results import QueryResult
from app.connectors.sdk import (
    ExposedColumn,
    ExposedItem,
    SchemaSnapshot,
    SourceContext,
    SqlQueryEngine,
    ToolEngine,
)
from app.core import metrics
from app.core.config import Settings
from app.core.errors import AppError, not_found
from app.db.base import utcnow
from app.db.session import TENANT_INFO_KEY
from app.identity.principal import Principal
from app.identity.service import Services
from app.llm.base import ChatMessage, LLMError, LLMProvider, Usage
from app.sources.keyring import SecretBox, source_aad
from app.sources.models import DataSource, ExposureObject, SchemaSnapshotRow, SourceAccess

log = structlog.get_logger(__name__)

DEFAULT_TITLE = "New conversation"
NO_SOURCES_ANSWER = (
    "No data sources are available to you yet. Ask a company admin to connect a source "
    "and choose which tables Persyst may use."
)


def result_aad(tenant_id: uuid.UUID, execution_id: uuid.UUID) -> bytes:
    return f"persyst:tool-result:{tenant_id}:{execution_id}".encode()


def month_start() -> datetime:
    now = datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------- conversations


async def get_conversation(
    db: AsyncSession, principal: Principal, conversation_id: uuid.UUID
) -> Conversation:
    conv = await db.get(Conversation, conversation_id, populate_existing=True)
    if conv is None or conv.user_id != principal.user.id:
        raise not_found("Conversation")
    return conv


async def list_conversations(db: AsyncSession, principal: Principal) -> list[Conversation]:
    return list(
        await db.scalars(
            select(Conversation)
            .where(Conversation.user_id == principal.user.id, Conversation.archived.is_(False))
            .order_by(Conversation.updated_at.desc())
            .limit(100)
        )
    )


# ---------------------------------------------------------------- quota


async def tokens_used_this_month(db: AsyncSession) -> int:
    total = await db.scalar(
        select(func.coalesce(func.sum(LlmUsage.input_tokens + LlmUsage.output_tokens), 0)).where(
            LlmUsage.created_at >= month_start()
        )
    )
    return int(total or 0)


def quota_for(principal: Principal, settings: Settings) -> int:
    value = principal.tenant.settings.get("quota_tokens_month")
    return (
        int(value) if isinstance(value, int) and value > 0 else settings.default_monthly_token_quota
    )


# ---------------------------------------------------------------- tools


async def accessible_sources(
    db: AsyncSession, principal: Principal, source_ids: list[uuid.UUID] | None
) -> list[DataSource]:
    stmt = select(DataSource).where(DataSource.status == "connected").order_by(DataSource.name)
    if not principal.is_admin:
        granted = select(SourceAccess.source_id).where(SourceAccess.user_id == principal.user.id)
        stmt = stmt.where((DataSource.access_scope == "all") | DataSource.id.in_(granted))
    sources = list(await db.scalars(stmt))
    if source_ids:
        wanted = set(source_ids)
        sources = [s for s in sources if s.id in wanted]
        if len(sources) != len(wanted):
            raise AppError(
                404, "source_unavailable", "One of the selected sources isn't available."
            )
    return sources


async def build_toolset(
    db: AsyncSession, sources: list[DataSource], *, box: SecretBox, settings: Settings
) -> Toolset:
    toolset = Toolset()
    taken: set[str] = set()
    for source in sources:
        engine = get_engine(source.engine)
        if not isinstance(engine, (SqlQueryEngine, ToolEngine)) or source.secret_enc is None:
            continue
        exposures = list(
            await db.scalars(
                select(ExposureObject).where(
                    ExposureObject.source_id == source.id, ExposureObject.enabled.is_(True)
                )
            )
        )
        if not exposures:
            continue
        latest = await db.scalar(
            select(SchemaSnapshotRow)
            .where(SchemaSnapshotRow.source_id == source.id)
            .order_by(SchemaSnapshotRow.version.desc())
            .limit(1)
        )
        if latest is None:
            continue
        snapshot = SchemaSnapshot.model_validate(latest.snapshot).by_path()
        objects: dict[str, ExposedObject] = {}
        items: list[ExposedItem] = []
        for exp in exposures:
            obj = snapshot.get(exp.path)
            if obj is None:
                continue  # exposed object disappeared; it simply isn't offered
            if obj.drift_gated and exp.fingerprint != obj.fingerprint():
                continue  # changed since the admin enabled it: needs review first
            if obj.requires_confirmation and exp.confirmed_at is None:
                continue
            settings_by_col = {c["name"]: c for c in exp.columns}
            visible = tuple(
                VisibleColumn(
                    name=c.name,
                    type=c.type,
                    description=settings_by_col.get(c.name, {}).get("description"),
                )
                for c in obj.columns
                if not settings_by_col.get(c.name, {}).get("hidden", False)
            )
            objects[exp.path] = ExposedObject(
                path=exp.path,
                kind=obj.kind,
                description=exp.description,
                synonyms=tuple(exp.synonyms),
                columns=visible,
                row_estimate=obj.row_estimate,
            )
            items.append(
                ExposedItem(
                    path=exp.path,
                    kind=obj.kind,
                    name=obj.name,
                    description=exp.description or obj.description,
                    synonyms=tuple(exp.synonyms),
                    columns=tuple(
                        ExposedColumn(name=c.name, type=c.type, description=c.description)
                        for c in visible
                    ),
                    row_estimate=obj.row_estimate,
                    meta=obj.meta,
                )
            )
        if not objects:
            continue
        secret = await box.decrypt(
            db, source.tenant_id, source_aad(source.tenant_id, source.id), source.secret_enc
        )
        ctx = SourceContext(
            tenant_id=source.tenant_id,
            source_id=source.id,
            config=engine.config_model.model_validate(source.config),
            secret=engine.secret_model.model_validate(secret),
            settings=settings,
            profile=source.profile,
            preset=catalog.presets().get(source.preset_id),
            # SQL engines that can enforce exposure themselves (DuckDB views) get it here.
            extras={
                "exposed_columns": {
                    path: [c.name for c in obj.columns] for path, obj in objects.items()
                }
            },
        )
        if isinstance(engine, ToolEngine):
            specs = {spec.action: spec for spec in engine.build_tools(ctx, items)}
            if not specs:
                continue
            slug = slugify(source.name, taken)
            toolset.sources[slug] = ApiSourceTools(
                source_id=source.id,
                name=source.name,
                slug=slug,
                engine=engine,
                ctx=ctx,
                exposed=items,
                specs=specs,
                max_rows=settings.query_max_rows,
            )
            continue
        slug = slugify(source.name, taken)
        toolset.sources[slug] = SourceTools(
            source_id=source.id,
            name=source.name,
            slug=slug,
            engine=engine,
            ctx=ctx,
            objects=objects,
            max_rows=settings.query_max_rows,
        )
    return toolset


# ---------------------------------------------------------------- history


async def load_history(
    db: AsyncSession, conversation_id: uuid.UUID, before: datetime, limit: int
) -> list[ChatMessage]:
    rows = list(
        await db.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.created_at < before,
                Message.status.in_(("complete", "clarify", "refused")),
            )
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
    )
    rows.reverse()
    summaries: dict[uuid.UUID, list[str]] = {}
    assistant_ids = [m.id for m in rows if m.role == "assistant"]
    if assistant_ids:
        for ex in await db.scalars(
            select(ToolExecution)
            .where(ToolExecution.message_id.in_(assistant_ids), ToolExecution.status == "ok")
            .order_by(ToolExecution.created_at)
        ):
            summaries.setdefault(ex.message_id, []).append(
                f"[Earlier query on {ex.source_name}: {ex.rendered_query} -> {ex.row_count} rows]"
            )
    history: list[ChatMessage] = []
    for m in rows:
        if m.role == "user":
            history.append(ChatMessage("user", m.content))
        else:
            extra = "\n".join(summaries.get(m.id, []))
            history.append(
                ChatMessage("assistant", (m.content + ("\n" + extra if extra else "")).strip())
            )
    return history


# ---------------------------------------------------------------- recorder


class DbRecorder:
    """Persists tool executions and usage, each in its own short transaction."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        box: SecretBox,
        settings: Settings,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        self.db = db
        self.box = box
        self.settings = settings
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.message_id = message_id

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
    ) -> None:
        result_enc = None
        if result is not None:
            result_enc = await self.box.encrypt(
                self.db,
                self.tenant_id,
                result_aad(self.tenant_id, execution_id),
                {"rows": result.rows},
            )
        self.db.add(
            ToolExecution(
                id=execution_id,
                tenant_id=self.tenant_id,
                message_id=self.message_id,
                source_id=source.source_id,
                source_name=source.name,
                tool_name=tool_name.split("__", 1)[-1],
                status=status,
                original_query=original_query[:20000],
                rendered_query=rendered_query,
                columns=[c.model_dump() for c in result.columns] if result else [],
                row_count=len(result.rows) if result else 0,
                truncated=result.truncated if result else False,
                result_enc=result_enc,
                error_code=error_code,
                error_message=error_message,
                duration_ms=duration_ms,
            )
        )
        await self.db.commit()
        metrics.tool_execution(source.engine.key, status, error_code, duration_ms)

    async def usage(self, *, model: str, usage: Usage) -> None:
        s = self.settings
        cost = (
            Decimal(usage.input_tokens) * Decimal(str(s.llm_price_input_per_mtok))
            + Decimal(usage.output_tokens) * Decimal(str(s.llm_price_output_per_mtok))
        ) / Decimal(1_000_000)
        self.db.add(
            LlmUsage(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                conversation_id=self.conversation_id,
                message_id=self.message_id,
                model=model[:100],
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_tokens=usage.cached_tokens,
                cost_usd=cost.quantize(Decimal("0.000001")),
            )
        )
        await self.db.commit()
        metrics.llm_tokens(model, usage.input_tokens, usage.output_tokens, usage.cached_tokens)


# ---------------------------------------------------------------- the turn


@dataclass
class PreparedTurn:
    tenant_id: uuid.UUID
    tenant_name: str
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID
    question: str
    toolset: Toolset
    history: list[ChatMessage]
    notices: list[str]
    no_tools_answer: str = NO_SOURCES_ANSWER


async def prepare_turn(
    db: AsyncSession,
    principal: Principal,
    conversation_id: uuid.UUID,
    text: str,
    source_ids: list[uuid.UUID] | None,
    *,
    svc: Services,
    provider: LLMProvider | None,
) -> PreparedTurn:
    settings = svc.settings
    if provider is None:
        raise AppError(
            503,
            "llm_not_configured",
            "The AI model isn't configured on this server (set PERSYST_OPENAI_API_KEY and "
            "PERSYST_LLM_MODEL_PRIMARY).",
        )
    if svc.limiter.hit(f"chat:{principal.user.id}", settings.chat_rate_limit_per_minute, 60):
        raise AppError(429, "rate_limited", "You're sending questions too quickly. Wait a moment.")

    conv = await get_conversation(db, principal, conversation_id)
    used = await tokens_used_this_month(db)
    quota = quota_for(principal, settings)
    if used >= quota:
        raise AppError(
            429,
            "quota_exceeded",
            "Your company has used this month's AI allowance. Ask an admin to raise the limit.",
        )
    notices: list[str] = []
    if used >= quota * 0.8:
        notices.append(
            f"Your company has used {used * 100 // quota}% of this month's AI allowance."
        )

    sources = await accessible_sources(db, principal, source_ids)
    toolset = await build_toolset(db, sources, box=svc.box, settings=settings)
    no_tools_answer = NO_SOURCES_ANSWER
    if sources and not toolset.sources and principal.is_admin:
        names = ", ".join(s.name for s in sources[:5])
        no_tools_answer = (
            f"{names} {'is' if len(sources) == 1 else 'are'} connected, but nothing in "
            f"{'it' if len(sources) == 1 else 'them'} is enabled for the AI yet. Open Connect, "
            "pick the source and use Choose data to select what Persyst may use."
        )

    now = utcnow()
    history = await load_history(db, conv.id, now, settings.chat_history_messages)
    user_msg = Message(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        conversation_id=conv.id,
        role="user",
        content=text,
        status="complete",
        created_at=now,
    )
    assistant_msg = Message(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        conversation_id=conv.id,
        role="assistant",
        content="",
        status="streaming",
        meta={"prompt_version": PROMPT_VERSION},
        created_at=utcnow(),
    )
    db.add_all([user_msg, assistant_msg])
    if conv.title == DEFAULT_TITLE:
        conv.title = text[:80] + ("…" if len(text) > 80 else "")
    conv.updated_at = utcnow()
    await db.commit()
    return PreparedTurn(
        tenant_id=principal.tenant_id,
        tenant_name=principal.tenant.name,
        user_id=principal.user.id,
        conversation_id=conv.id,
        user_message_id=user_msg.id,
        assistant_message_id=assistant_msg.id,
        question=text,
        toolset=toolset,
        history=history,
        notices=notices,
        no_tools_answer=no_tools_answer,
    )


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()


async def _finalize(
    db: AsyncSession,
    turn: PreparedTurn,
    outcome: Outcome,
    status: str,
    duration_ms: int,
    error: dict[str, str] | None,
) -> None:
    metrics.chat_turn(status)
    msg = await db.get(Message, turn.assistant_message_id, populate_existing=True)
    if msg is None:
        return
    msg.content = outcome.content
    msg.status = status
    msg.input_tokens = outcome.input_tokens
    msg.output_tokens = outcome.output_tokens
    msg.meta = {
        **(msg.meta or {}),
        "interpreted_question": outcome.interpreted_question,
        "clarify": outcome.clarify,
        "timeline": outcome.timeline,
        "notices": [*turn.notices, *outcome.notices],
        "source_ids": outcome.source_ids,
        "model": outcome.model,
        "duration_ms": duration_ms,
        **({"error": error} if error else {}),
    }
    await db.commit()


async def stream_turn(
    turn: PreparedTurn,
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: LLMProvider,
    svc: Services,
) -> AsyncIterator[bytes]:
    started = time.perf_counter()
    async with sessionmaker() as db:
        db.info[TENANT_INFO_KEY] = turn.tenant_id
        outcome = Outcome()
        yield sse(
            "message",
            {
                "conversation_id": str(turn.conversation_id),
                "user_message_id": str(turn.user_message_id),
                "assistant_message_id": str(turn.assistant_message_id),
            },
        )
        for notice in turn.notices:
            yield sse("notice", {"text": notice})

        if not turn.toolset.sources:
            outcome.content = turn.no_tools_answer
            yield sse("delta", {"text": turn.no_tools_answer})
            await _finalize(db, turn, outcome, "refused", 0, None)
            yield sse(
                "done",
                {"assistant_message_id": str(turn.assistant_message_id), "status": "refused"},
            )
            return

        recorder = DbRecorder(
            db,
            box=svc.box,
            settings=svc.settings,
            tenant_id=turn.tenant_id,
            user_id=turn.user_id,
            conversation_id=turn.conversation_id,
            message_id=turn.assistant_message_id,
        )
        identifier = hashlib.sha256(f"{turn.tenant_id}:{turn.user_id}".encode()).hexdigest()[:32]
        agent = Agent(
            provider=provider,
            toolset=turn.toolset,
            recorder=recorder,
            settings=svc.settings,
            safety_identifier=identifier,
        )
        system = system_prompt(turn.tenant_name, turn.toolset.digest())
        try:
            async for name, data in agent.run(system, turn.history, turn.question):
                yield sse(name, data)
        except LLMError as exc:
            outcome = agent.outcome
            await _finalize(
                db,
                turn,
                outcome,
                "error",
                _elapsed(started),
                {"code": exc.code, "message": exc.message},
            )
            yield sse("error", {"code": exc.code, "message": exc.message})
            return
        except asyncio.CancelledError:
            # Client went away: record it without blocking cancellation.
            asyncio.get_running_loop().create_task(
                _mark_cancelled(sessionmaker, turn, agent.outcome, _elapsed(started))
            )
            raise
        except Exception:
            log.exception("chat.turn_failed")
            await db.rollback()
            error = {"code": "internal_error", "message": "Something went wrong answering this."}
            await _finalize(db, turn, agent.outcome, "error", _elapsed(started), error)
            yield sse("error", error)
            return

        outcome = agent.outcome
        duration = _elapsed(started)
        await _finalize(db, turn, outcome, outcome.status, duration, None)
        conv = await db.get(Conversation, turn.conversation_id, populate_existing=True)
        if conv is not None:
            conv.updated_at = utcnow()
            await db.commit()
        yield sse(
            "done",
            {
                "assistant_message_id": str(turn.assistant_message_id),
                "status": outcome.status,
                "source_ids": outcome.source_ids,
                "execution_ids": outcome.execution_ids,
                "usage": {
                    "input_tokens": outcome.input_tokens,
                    "output_tokens": outcome.output_tokens,
                },
                "duration_ms": duration,
                "timeline": outcome.timeline,
            },
        )


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def _mark_cancelled(
    sessionmaker: async_sessionmaker[AsyncSession],
    turn: PreparedTurn,
    outcome: Outcome,
    duration: int,
) -> None:
    try:
        async with sessionmaker() as db:
            db.info[TENANT_INFO_KEY] = turn.tenant_id
            await _finalize(db, turn, outcome, "cancelled", duration, None)
    except Exception:
        log.warning("chat.mark_cancelled_failed")


# ---------------------------------------------------------------- results


async def get_execution(
    db: AsyncSession, principal: Principal, execution_id: uuid.UUID
) -> ToolExecution:
    ex = await db.get(ToolExecution, execution_id)
    if ex is None:
        raise not_found("Result")
    msg = await db.get(Message, ex.message_id)
    conv = await db.get(Conversation, msg.conversation_id) if msg else None
    if conv is None or conv.user_id != principal.user.id:
        raise not_found("Result")
    return ex


async def execution_rows(db: AsyncSession, ex: ToolExecution, box: SecretBox) -> list[list[Any]]:
    if ex.result_enc is None:
        return []
    data = await box.decrypt(db, ex.tenant_id, result_aad(ex.tenant_id, ex.id), ex.result_enc)
    rows = data.get("rows", [])
    return rows if isinstance(rows, list) else []
