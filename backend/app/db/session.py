"""Engine/session setup with automatic tenant context.

Every transaction runs `set_config('app.tenant_id', ..., true)` from `session.info["tenant_id"]`
(empty string when unset). Row-level security policies read that setting, so a session that
was never bound to a tenant sees no tenant rows and can't write any. It fails closed.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, SessionTransaction

TENANT_INFO_KEY = "tenant_id"


class TenantScopedSession(Session):
    """Sync session class used under AsyncSession; carries the tenant context listener."""


@event.listens_for(TenantScopedSession, "after_begin")
def _apply_tenant_context(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    tenant_id = session.info.get(TENANT_INFO_KEY)
    connection.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(tenant_id) if tenant_id else ""},
    )


class Database:
    def __init__(self, url: str, **engine_kwargs: Any) -> None:
        options: dict[str, Any] = {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 10}
        options.update(engine_kwargs)
        self.engine: AsyncEngine = create_async_engine(url, **options)
        self.sessionmaker = async_sessionmaker(
            self.engine, expire_on_commit=False, sync_session_class=TenantScopedSession
        )

    async def dispose(self) -> None:
        await self.engine.dispose()


async def bind_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Point the session at a tenant. Ends any open (read-only) transaction first, so the
    next statement starts a new transaction with the new tenant context."""
    if session.in_transaction():
        if session.new or session.dirty or session.deleted:
            raise RuntimeError("bind_tenant called with pending changes")
        await session.rollback()
    session.info[TENANT_INFO_KEY] = tenant_id
