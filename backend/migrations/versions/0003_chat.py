"""Chat: conversations, messages, tool executions, LLM usage.

Revision ID: 0003_chat
Revises: 0002_connectors
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.roles import APP_ROLE, PLATFORM_ROLE

revision: str = "0003_chat"
down_revision: str | None = "0002_connectors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")
TABLES = ["conversations", "messages", "tool_executions", "llm_usage"]


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("archived", sa.Boolean, server_default="false", nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
        _tenant_fk("conversations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_conversations_tenant_id_user_id_users",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id_id"),
    )
    op.create_index(
        "ix_conversations_user_id_updated_at", "conversations", ["user_id", "updated_at"]
    )

    op.create_table(
        "messages",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text, server_default="", nullable=False),
        sa.Column("status", sa.String(16), server_default="complete", nullable=False),
        sa.Column("meta", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("input_tokens", sa.Integer, server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer, server_default="0", nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
        _tenant_fk("messages"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            name="fk_messages_tenant_id_conversation_id_conversations",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_messages_tenant_id_id"),
        sa.CheckConstraint("role IN ('user','assistant')", name="ck_messages_role"),
    )
    op.create_index(
        "ix_messages_conversation_id_created_at", "messages", ["conversation_id", "created_at"]
    )

    op.create_table(
        "tool_executions",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=True),
        sa.Column("source_name", sa.String(120), nullable=True),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("original_query", sa.Text, nullable=True),
        sa.Column("rendered_query", sa.Text, nullable=True),
        sa.Column("columns", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("row_count", sa.Integer, server_default="0", nullable=False),
        sa.Column("truncated", sa.Boolean, server_default="false", nullable=False),
        sa.Column("result_enc", sa.LargeBinary, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("duration_ms", sa.Integer, server_default="0", nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_executions"),
        _tenant_fk("tool_executions"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["messages.tenant_id", "messages.id"],
            name="fk_tool_executions_tenant_id_message_id_messages",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["data_sources.id"],
            name="fk_tool_executions_source_id_data_sources",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("status IN ('ok','rejected','error')", name="ck_tool_executions_status"),
    )
    op.create_index("ix_tool_executions_message_id", "tool_executions", ["message_id"])

    op.create_table(
        "llm_usage",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("conversation_id", UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", UUID(as_uuid=True), nullable=True),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_tokens", sa.Integer, server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer, server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.Integer, server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), server_default="0", nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_llm_usage"),
        _tenant_fk("llm_usage"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_llm_usage_user_id_users", ondelete="SET NULL"
        ),
    )
    op.create_index("ix_llm_usage_tenant_id_created_at", "llm_usage", ["tenant_id", "created_at"])

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = persyst_current_tenant()) "
            "WITH CHECK (tenant_id = persyst_current_tenant())"
        )

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON conversations TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON messages TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON tool_executions TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON llm_usage TO {APP_ROLE}")  # append-only

    # Platform console: usage totals per tenant (numbers only, never content).
    op.execute(
        """
        CREATE FUNCTION persyst_platform_usage(p_since timestamptz)
        RETURNS TABLE (tenant_id uuid, input_tokens bigint, output_tokens bigint,
                       cost_usd numeric, questions bigint)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT u.tenant_id, sum(u.input_tokens)::bigint, sum(u.output_tokens)::bigint,
                   sum(u.cost_usd), count(DISTINCT u.message_id)
            FROM llm_usage u
            WHERE u.created_at >= p_since
            GROUP BY u.tenant_id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION persyst_platform_usage(timestamptz) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION persyst_platform_usage(timestamptz) TO {PLATFORM_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS persyst_platform_usage(timestamptz)")
    for table in ("llm_usage", "tool_executions", "messages", "conversations"):
        op.drop_table(table)
