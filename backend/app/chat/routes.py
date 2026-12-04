from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.deps import DB, AdminPrincipal, CurrentPrincipal, Svc
from app.chat import service
from app.chat.models import Conversation, LlmUsage, Message, ToolExecution
from app.identity.models import User

router = APIRouter(tags=["chat"])

PREVIEW_ROWS = 100


class ConversationCreateIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class ConversationUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    archived: bool | None = None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    archived: bool
    created_at: datetime
    updated_at: datetime


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    source_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)


class ExecutionOut(BaseModel):
    id: uuid.UUID
    source_id: uuid.UUID | None
    source_name: str | None
    tool_name: str
    status: str
    query: str | None
    columns: list[dict[str, Any]]
    row_count: int
    truncated: bool
    preview_rows: list[list[Any]]
    error_code: str | None
    error_message: str | None
    duration_ms: int


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    status: str
    meta: dict[str, Any]
    created_at: datetime
    executions: list[ExecutionOut]


class RowsOut(BaseModel):
    columns: list[dict[str, Any]]
    rows: list[list[Any]]
    offset: int
    total: int
    truncated: bool


# ---------------------------------------------------------------- conversations


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    data: ConversationCreateIn, principal: CurrentPrincipal, db: DB
) -> ConversationOut:
    conv = Conversation(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        user_id=principal.user.id,
        title=(data.title or "").strip() or service.DEFAULT_TITLE,
    )
    db.add(conv)
    await db.commit()
    return ConversationOut.model_validate(conv)


@router.get("/conversations")
async def list_conversations(principal: CurrentPrincipal, db: DB) -> list[ConversationOut]:
    return [
        ConversationOut.model_validate(c) for c in await service.list_conversations(db, principal)
    ]


@router.patch("/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: uuid.UUID, data: ConversationUpdateIn, principal: CurrentPrincipal, db: DB
) -> ConversationOut:
    conv = await service.get_conversation(db, principal, conversation_id)
    if data.title is not None:
        conv.title = data.title.strip()
    if data.archived is not None:
        conv.archived = data.archived
    await db.commit()
    return ConversationOut.model_validate(conv)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, principal: CurrentPrincipal, db: DB
) -> None:
    conv = await service.get_conversation(db, principal, conversation_id)
    await db.delete(conv)
    await db.commit()


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DB,
    svc: Svc,
    rows: Annotated[bool, Query(description="Include result preview rows.")] = True,
) -> list[MessageOut]:
    """With rows=false this is a light overview: no results are decrypted; tables load on
    demand from /tool-executions/{id}/rows."""
    conv = await service.get_conversation(db, principal, conversation_id)
    messages = list(
        await db.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at)
        )
    )
    executions: dict[uuid.UUID, list[ToolExecution]] = {}
    ids = [m.id for m in messages if m.role == "assistant"]
    if ids:
        for ex in await db.scalars(
            select(ToolExecution)
            .where(ToolExecution.message_id.in_(ids))
            .order_by(ToolExecution.created_at)
        ):
            executions.setdefault(ex.message_id, []).append(ex)
    out: list[MessageOut] = []
    for m in messages:
        exs = []
        for ex in executions.get(m.id, []):
            preview = (await service.execution_rows(db, ex, svc.box))[:PREVIEW_ROWS] if rows else []
            exs.append(_execution_out(ex, preview))
        out.append(
            MessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                status=m.status,
                meta=m.meta,
                created_at=m.created_at,
                executions=exs,
            )
        )
    return out


def _execution_out(ex: ToolExecution, rows: list[list[Any]]) -> ExecutionOut:
    return ExecutionOut(
        id=ex.id,
        source_id=ex.source_id,
        source_name=ex.source_name,
        tool_name=ex.tool_name,
        status=ex.status,
        query=ex.rendered_query or ex.original_query,
        columns=ex.columns,
        row_count=ex.row_count,
        truncated=ex.truncated,
        preview_rows=rows,
        error_code=ex.error_code,
        error_message=ex.error_message,
        duration_ms=ex.duration_ms,
    )


# ---------------------------------------------------------------- ask (SSE)


@router.post(
    "/conversations/{conversation_id}/messages",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def ask(
    conversation_id: uuid.UUID,
    data: AskIn,
    request: Request,
    principal: CurrentPrincipal,
    db: DB,
    svc: Svc,
) -> StreamingResponse:
    """Ask a question. Streams Server-Sent Events:
    message, notice, step, understood_as, delta, tool_started, tool_result, tool_error,
    clarify, done, error."""
    provider = request.app.state.llm
    turn = await service.prepare_turn(
        db,
        principal,
        conversation_id,
        data.text.strip(),
        data.source_ids,
        svc=svc,
        provider=provider,
    )
    return StreamingResponse(
        service.stream_turn(
            turn, sessionmaker=request.app.state.db.sessionmaker, provider=provider, svc=svc
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------- results


@router.get("/tool-executions/{execution_id}/rows")
async def execution_rows(
    execution_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DB,
    svc: Svc,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> RowsOut:
    """'Load more' for result tables."""
    ex = await service.get_execution(db, principal, execution_id)
    rows = await service.execution_rows(db, ex, svc.box)
    return RowsOut(
        columns=ex.columns,
        rows=rows[offset : offset + limit],
        offset=offset,
        total=len(rows),
        truncated=ex.truncated,
    )


def _csv_cell(value: Any) -> Any:
    # Prevent CSV/formula injection when the file is opened in a spreadsheet.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@router.get("/tool-executions/{execution_id}/export.csv")
async def export_csv(
    execution_id: uuid.UUID, principal: CurrentPrincipal, db: DB, svc: Svc
) -> Response:
    ex = await service.get_execution(db, principal, execution_id)
    rows = await service.execution_rows(db, ex, svc.box)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([_csv_cell(c.get("name", "")) for c in ex.columns])
    for row in rows:
        writer.writerow([_csv_cell(v) for v in row])
    name = f"persyst-result-{str(ex.id)[:8]}.csv"
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---------------------------------------------------------------- usage


class UsageUserOut(BaseModel):
    user_id: uuid.UUID | None
    username: str | None
    tokens: int
    questions: int


class UsageSourceOut(BaseModel):
    source_id: uuid.UUID | None
    source_name: str | None
    queries: int
    failed: int


class UsageOut(BaseModel):
    month_start: datetime
    input_tokens: int
    output_tokens: int
    cost_usd: str
    quota_tokens: int
    used_percent: float
    by_user: list[UsageUserOut]
    by_source: list[UsageSourceOut]


@router.get("/usage")
async def usage(principal: AdminPrincipal, db: DB, svc: Svc) -> UsageOut:
    since = service.month_start()
    totals = (
        await db.execute(
            select(
                func.coalesce(func.sum(LlmUsage.input_tokens), 0),
                func.coalesce(func.sum(LlmUsage.output_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cost_usd), 0),
            ).where(LlmUsage.created_at >= since)
        )
    ).one()
    per_user = await db.execute(
        select(
            LlmUsage.user_id,
            User.username,
            func.sum(LlmUsage.input_tokens + LlmUsage.output_tokens),
            func.count(func.distinct(LlmUsage.message_id)),
        )
        .join(User, User.id == LlmUsage.user_id, isouter=True)
        .where(LlmUsage.created_at >= since)
        .group_by(LlmUsage.user_id, User.username)
        .order_by(func.sum(LlmUsage.input_tokens + LlmUsage.output_tokens).desc())
    )
    per_source = await db.execute(
        select(
            ToolExecution.source_id,
            ToolExecution.source_name,
            func.count(),
            func.count().filter(ToolExecution.status != "ok"),
        )
        .where(ToolExecution.created_at >= since)
        .group_by(ToolExecution.source_id, ToolExecution.source_name)
        .order_by(func.count().desc())
    )
    quota = service.quota_for(principal, svc.settings)
    used = int(totals[0]) + int(totals[1])
    return UsageOut(
        month_start=since,
        input_tokens=int(totals[0]),
        output_tokens=int(totals[1]),
        cost_usd=str(totals[2]),
        quota_tokens=quota,
        used_percent=round(used * 100 / quota, 1) if quota else 0.0,
        by_user=[
            UsageUserOut(user_id=r[0], username=r[1], tokens=int(r[2] or 0), questions=int(r[3]))
            for r in per_user
        ],
        by_source=[
            UsageSourceOut(source_id=r[0], source_name=r[1], queries=int(r[2]), failed=int(r[3]))
            for r in per_source
        ],
    )
