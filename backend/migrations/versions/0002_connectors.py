"""Connectors: tenant keys, data sources, snapshots, exposure, access, connector requests,
notifications, platform admins + platform role functions.

Revision ID: 0002_connectors
Revises: 0001_foundation
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.roles import APP_ROLE, PLATFORM_ROLE

revision: str = "0002_connectors"
down_revision: str | None = "0001_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")
EMPTY_OBJ = sa.text("'{}'::jsonb")
EMPTY_ARR = sa.text("'[]'::jsonb")

TENANT_TABLES = [
    "tenant_keys",
    "data_sources",
    "schema_snapshots",
    "exposure_objects",
    "source_access",
    "connector_requests",
    "notifications",
]


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="CASCADE"
    )


def _source_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "source_id"],
        ["data_sources.tenant_id", "data_sources.id"],
        name=f"fk_{table}_tenant_id_source_id_data_sources",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "tenant_keys",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("wrapped_dek", sa.LargeBinary, nullable=False),
        sa.Column("key_provider", sa.String(32), nullable=False),
        sa.Column("key_id", sa.String(256), nullable=False),
        sa.Column("active", sa.Boolean, server_default="true", nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tenant_keys"),
        _tenant_fk("tenant_keys"),
        sa.UniqueConstraint("tenant_id", "version", name="uq_tenant_keys_tenant_id_version"),
    )

    op.create_table(
        "data_sources",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("engine", sa.String(32), nullable=False),
        sa.Column("preset_id", sa.String(64), nullable=False),
        sa.Column("profile", sa.String(32), nullable=True),
        sa.Column("status", sa.String(16), server_default="draft", nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("secret_enc", sa.LargeBinary, nullable=True),
        sa.Column("config_version", sa.Integer, server_default="1", nullable=False),
        sa.Column("access_scope", sa.String(16), server_default="all", nullable=False),
        sa.Column("last_tested_at", TS, nullable=True),
        sa.Column("last_test", JSONB, nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("schema_synced_at", TS, nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_data_sources"),
        _tenant_fk("data_sources"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_data_sources_created_by_users",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("tenant_id", "name", name="uq_data_sources_tenant_id_name"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_data_sources_tenant_id_id"),
        sa.CheckConstraint(
            "status IN ('draft','connected','error','disabled')", name="ck_data_sources_status"
        ),
        sa.CheckConstraint("access_scope IN ('all','users')", name="ck_data_sources_access_scope"),
    )

    op.create_table(
        "schema_snapshots",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("diff", JSONB, server_default=EMPTY_OBJ, nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_schema_snapshots"),
        _tenant_fk("schema_snapshots"),
        _source_fk("schema_snapshots"),
        sa.UniqueConstraint("source_id", "version", name="uq_schema_snapshots_source_id_version"),
    )

    op.create_table(
        "exposure_objects",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("enabled", sa.Boolean, server_default="true", nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("synonyms", JSONB, server_default=EMPTY_ARR, nullable=False),
        sa.Column("columns", JSONB, server_default=EMPTY_ARR, nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_exposure_objects"),
        _tenant_fk("exposure_objects"),
        _source_fk("exposure_objects"),
        sa.UniqueConstraint("source_id", "path", name="uq_exposure_objects_source_id_path"),
    )

    op.create_table(
        "source_access",
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("source_id", "user_id", name="pk_source_access"),
        _tenant_fk("source_access"),
        _source_fk("source_access"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_source_access_tenant_id_user_id_users",
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "connector_requests",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("tool_name", sa.String(120), nullable=False),
        sa.Column("group_key", sa.String(120), nullable=False),
        sa.Column("docs_url", sa.String(500), nullable=True),
        sa.Column("use_case", sa.Text, nullable=True),
        sa.Column("urgency", sa.String(16), server_default="normal", nullable=False),
        sa.Column("using_workaround", sa.Boolean, server_default="false", nullable=False),
        sa.Column("status", sa.String(16), server_default="requested", nullable=False),
        sa.Column("decline_reason", sa.Text, nullable=True),
        sa.Column("resolved_preset_id", sa.String(64), nullable=True),
        sa.Column("requested_by", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_connector_requests"),
        _tenant_fk("connector_requests"),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name="fk_connector_requests_requested_by_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "urgency IN ('low','normal','high')", name="ck_connector_requests_urgency"
        ),
        sa.CheckConstraint(
            "status IN ('requested','planned','in_progress','available','declined')",
            name="ck_connector_requests_status",
        ),
    )

    op.create_table(
        "connector_request_groups",
        sa.Column("group_key", sa.String(120), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("request_count", sa.Integer, server_default="0", nullable=False),
        sa.Column("status", sa.String(16), server_default="requested", nullable=False),
        sa.Column("internal_notes", sa.Text, nullable=True),
        sa.Column("preset_id", sa.String(64), nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("group_key", name="pk_connector_request_groups"),
    )

    op.create_table(
        "notifications",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text, nullable=True),
        sa.Column("link", sa.String(500), nullable=True),
        sa.Column("read_at", TS, nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_notifications"),
        _tenant_fk("notifications"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_notifications_tenant_id_user_id_users",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_notifications_user_id_created_at", "notifications", ["user_id", "created_at"]
    )

    op.create_table(
        "platform_admins",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("last_login_at", TS, nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_platform_admins"),
        sa.UniqueConstraint("email", name="uq_platform_admins_email"),
    )

    # ------------------------------------------------------------ RLS
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = persyst_current_tenant()) "
            "WITH CHECK (tenant_id = persyst_current_tenant())"
        )

    # ------------------------------------------------------------ app role grants
    op.execute(f"GRANT SELECT, INSERT ON tenant_keys TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON data_sources TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON schema_snapshots TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON exposure_objects TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON source_access TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON connector_requests TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON notifications TO {APP_ROLE}")
    # No grants on connector_request_groups or platform_admins for the app role.

    op.execute(
        """
        CREATE FUNCTION persyst_bump_request_group(p_key text, p_display text)
        RETURNS TABLE (request_count integer, status varchar)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            INSERT INTO connector_request_groups AS g (group_key, display_name, request_count)
            VALUES (p_key, p_display, 1)
            ON CONFLICT (group_key)
            DO UPDATE SET request_count = g.request_count + 1, updated_at = now()
            RETURNING g.request_count, g.status
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION persyst_bump_request_group(text, text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION persyst_bump_request_group(text, text) TO {APP_ROLE}")

    # ------------------------------------------------------------ platform role
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON platform_admins TO {PLATFORM_ROLE}")
    op.execute(f"GRANT SELECT, UPDATE ON connector_request_groups TO {PLATFORM_ROLE}")

    op.execute(
        """
        CREATE FUNCTION persyst_platform_tenants()
        RETURNS TABLE (id uuid, tenant_code varchar, name varchar, status varchar,
                       created_at timestamptz, user_count bigint, admin_count bigint,
                       source_count bigint, connected_source_count bigint)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT t.id, t.tenant_code, t.name, t.status, t.created_at,
                   (SELECT count(*) FROM users u WHERE u.tenant_id = t.id),
                   (SELECT count(*) FROM users u WHERE u.tenant_id = t.id
                        AND u.role = 'admin' AND u.status = 'active'),
                   (SELECT count(*) FROM data_sources d WHERE d.tenant_id = t.id),
                   (SELECT count(*) FROM data_sources d WHERE d.tenant_id = t.id
                        AND d.status = 'connected')
            FROM tenants t
            ORDER BY t.created_at DESC
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION persyst_platform_set_tenant_status(p_id uuid, p_status text)
        RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        BEGIN
            IF p_status NOT IN ('active', 'suspended') THEN
                RAISE EXCEPTION 'invalid tenant status %', p_status;
            END IF;
            UPDATE tenants SET status = p_status, updated_at = now() WHERE id = p_id;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            IF p_status = 'suspended' THEN
                UPDATE auth_sessions SET revoked_at = now()
                WHERE tenant_id = p_id AND revoked_at IS NULL;
            END IF;
            RETURN true;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION persyst_platform_requests(p_group text)
        RETURNS TABLE (id uuid, tenant_code varchar, tenant_name varchar, tool_name varchar,
                       docs_url varchar, use_case text, urgency varchar,
                       using_workaround boolean, status varchar, created_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT r.id, t.tenant_code, t.name, r.tool_name, r.docs_url, r.use_case,
                   r.urgency, r.using_workaround, r.status, r.created_at
            FROM connector_requests r JOIN tenants t ON t.id = r.tenant_id
            WHERE r.group_key = p_group
            ORDER BY r.created_at
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION persyst_platform_set_group_status(
            p_group text, p_status text, p_reason text, p_preset text,
            p_title text, p_body text, p_link text)
        RETURNS TABLE (tenant_id uuid, user_id uuid, email varchar, tenant_name varchar)
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        #variable_conflict use_column
        BEGIN
            IF p_status NOT IN ('requested','planned','in_progress','available','declined') THEN
                RAISE EXCEPTION 'invalid request status %', p_status;
            END IF;
            UPDATE connector_request_groups
               SET status = p_status, preset_id = coalesce(p_preset, preset_id), updated_at = now()
             WHERE group_key = p_group;
            IF NOT FOUND THEN
                RETURN;
            END IF;
            UPDATE connector_requests
               SET status = p_status,
                   decline_reason = CASE WHEN p_status = 'declined' THEN p_reason END,
                   resolved_preset_id = coalesce(p_preset, resolved_preset_id),
                   updated_at = now()
             WHERE group_key = p_group;
            RETURN QUERY
            WITH targets AS (
                SELECT DISTINCT r.tenant_id, r.requested_by AS user_id
                FROM connector_requests r
                JOIN users u ON u.id = r.requested_by AND u.status = 'active'
                WHERE r.group_key = p_group
            ), inserted AS (
                INSERT INTO notifications (id, tenant_id, user_id, kind, title, body, link)
                SELECT gen_random_uuid(), tg.tenant_id, tg.user_id, 'connector_request',
                       p_title, p_body, p_link
                FROM targets tg
                RETURNING notifications.tenant_id, notifications.user_id
            )
            SELECT i.tenant_id, i.user_id, u.email, t.name
            FROM inserted i
            JOIN users u ON u.id = i.user_id
            JOIN tenants t ON t.id = i.tenant_id;
        END
        $$
        """
    )
    for fn in (
        "persyst_platform_tenants()",
        "persyst_platform_set_tenant_status(uuid, text)",
        "persyst_platform_requests(text)",
        "persyst_platform_set_group_status(text, text, text, text, text, text, text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {PLATFORM_ROLE}")


def downgrade() -> None:
    for fn in (
        "persyst_platform_set_group_status(text, text, text, text, text, text, text)",
        "persyst_platform_requests(text)",
        "persyst_platform_set_tenant_status(uuid, text)",
        "persyst_platform_tenants()",
        "persyst_bump_request_group(text, text)",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
    for table in (
        "platform_admins",
        "notifications",
        "connector_request_groups",
        "connector_requests",
        "source_access",
        "exposure_objects",
        "schema_snapshots",
        "data_sources",
        "tenant_keys",
    ):
        op.drop_table(table)
