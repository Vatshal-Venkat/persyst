"""The hand-written migration must match the SQLAlchemy models exactly."""

from __future__ import annotations

from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Base


async def test_models_match_migrated_schema(owner_engine: AsyncEngine) -> None:
    def _diff(sync_conn: Any) -> list[Any]:
        ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
        return list(compare_metadata(ctx, Base.metadata))

    async with owner_engine.connect() as conn:
        diff = await conn.run_sync(_diff)
    assert diff == [], diff
