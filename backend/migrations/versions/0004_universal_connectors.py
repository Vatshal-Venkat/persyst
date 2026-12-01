"""Universal connectors (M3): exposure fingerprints + admin confirmations, uploaded files.

Revision ID: 0004_universal_connectors
Revises: 0003_chat
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from app.db.roles import APP_ROLE

revision: str = "0004_universal_connectors"
down_revision: str | None = "0003_chat"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")


def upgrade() -> None:
    # Fingerprint of the object definition the admin exposed (MCP tool schema/annotations,
    # REST operation, ...). Untrusted tools are only offered while it still matches.
    op.add_column("exposure_objects", sa.Column("fingerprint", sa.String(64), nullable=True))
    # Set when the admin explicitly confirmed a tool that may not be read-only.
    op.add_column("exposure_objects", sa.Column("confirmed_at", TS, nullable=True))
    op.add_column("exposure_objects", sa.Column("confirmed_by", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_exposure_objects_confirmed_by_users",
        "exposure_objects",
        "users",
        ["confirmed_by"],
        ["id"],
        ondelete="SET NULL",
    )

    # Files uploaded to a "CSV / Excel" source. The bytes live in object storage keyed by
    # tenant (local dir in dev, S3 later); this row is the catalogue.
    op.create_table(
        "source_files",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("table_name", sa.String(128), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("sheet", sa.String(255), nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_source_files_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_id"],
            ["data_sources.tenant_id", "data_sources.id"],
            name="fk_source_files_tenant_id_data_sources",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_source_files_created_by_users",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("source_id", "table_name", name="uq_source_files_source_id_table_name"),
    )
    op.create_index("ix_source_files_source_id", "source_files", ["source_id"])
    op.execute("ALTER TABLE source_files ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE source_files FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON source_files "
        "USING (tenant_id = persyst_current_tenant()) "
        "WITH CHECK (tenant_id = persyst_current_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON source_files TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("source_files")
    op.drop_constraint("fk_exposure_objects_confirmed_by_users", "exposure_objects")
    for col in ("confirmed_by", "confirmed_at", "fingerprint"):
        op.drop_column("exposure_objects", col)
