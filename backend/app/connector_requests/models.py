from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

REQUEST_STATUSES = ("requested", "planned", "in_progress", "available", "declined")


class ConnectorRequest(TimestampMixin, Base):
    """A tenant asking for a tool we don't support yet (tenant-scoped, RLS)."""

    __tablename__ = "connector_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    tool_name: Mapped[str] = mapped_column(String(120))
    group_key: Mapped[str] = mapped_column(String(120))
    docs_url: Mapped[str | None] = mapped_column(String(500))
    use_case: Mapped[str | None] = mapped_column(Text)
    urgency: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal")
    using_workaround: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16), default="requested", server_default="requested")
    decline_reason: Mapped[str | None] = mapped_column(Text)
    resolved_preset_id: Mapped[str | None] = mapped_column(String(64))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class ConnectorRequestGroup(TimestampMixin, Base):
    """Platform-level rollup of requests for the same tool across tenants. Not tenant data:
    the app role has no direct access; it bumps counts through a SECURITY DEFINER function."""

    __tablename__ = "connector_request_groups"

    group_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(120))
    request_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="requested", server_default="requested")
    internal_notes: Mapped[str | None] = mapped_column(Text)
    preset_id: Mapped[str | None] = mapped_column(String(64))
