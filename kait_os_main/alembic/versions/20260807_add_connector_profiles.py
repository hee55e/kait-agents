"""add normalized Connector Profile persistence

Revision ID: 20260807_add_connector_profiles
Revises: 20260806_canonicalize_admin_tool_bindings
Create Date: 2026-08-07
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision = "20260807_add_connector_profiles"
down_revision = "20260806_canonicalize_admin_tool_bindings"
branch_labels = None
depends_on = None


_SQLITE_REVISION_TRIGGER_NAME = "trg_connector_profile_revision_immutable"
_SQLITE_REVISION_TRIGGER_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {_SQLITE_REVISION_TRIGGER_NAME}
BEFORE UPDATE ON connector_profile_revisions
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'connector_profile_revisions are immutable; create a new revision');
END
"""


_SQLITE_ASSIGNMENT_PIN_INSERT_TRIGGER_NAME = (
    "trg_ai_connector_profile_assignment_pin_owner_insert"
)
_SQLITE_ASSIGNMENT_PIN_UPDATE_TRIGGER_NAME = (
    "trg_ai_connector_profile_assignment_pin_owner_update"
)
_SQLITE_ASSIGNMENT_PIN_OWNER_WHEN = """
NEW.pinned_revision_id IS NOT NULL
AND NOT EXISTS (
    SELECT 1
    FROM connector_profile_revisions AS revision
    WHERE revision.profile_id = NEW.profile_id
      AND revision.revision_id = NEW.pinned_revision_id
)
""".strip()
_SQLITE_ASSIGNMENT_PIN_INSERT_TRIGGER_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {_SQLITE_ASSIGNMENT_PIN_INSERT_TRIGGER_NAME}
BEFORE INSERT ON ai_connector_profile_assignments
FOR EACH ROW
WHEN {_SQLITE_ASSIGNMENT_PIN_OWNER_WHEN}
BEGIN
    SELECT RAISE(ABORT, 'pinned Connector Profile revision must belong to assignment profile');
END
"""
_SQLITE_ASSIGNMENT_PIN_UPDATE_TRIGGER_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {_SQLITE_ASSIGNMENT_PIN_UPDATE_TRIGGER_NAME}
BEFORE UPDATE OF profile_id, pinned_revision_id ON ai_connector_profile_assignments
FOR EACH ROW
WHEN {_SQLITE_ASSIGNMENT_PIN_OWNER_WHEN}
BEGIN
    SELECT RAISE(ABORT, 'pinned Connector Profile revision must belong to assignment profile');
END
"""


def _uuid_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(36)


def _json_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.JSONB(astext_type=sa.Text())
    return sa.JSON()


def upgrade() -> None:
    bind = op.get_bind()
    uuid_type = _uuid_type(bind)
    json_type = _json_type(bind)

    op.create_table(
        "connector_profiles",
        sa.Column("profile_id", uuid_type, primary_key=True),
        sa.Column(
            "user_id",
            uuid_type,
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "name", name="uq_connector_profiles_user_name"),
    )
    op.create_index("idx_connector_profiles_user_id", "connector_profiles", ["user_id"])

    op.create_table(
        "connector_profile_revisions",
        sa.Column("revision_id", uuid_type, primary_key=True),
        sa.Column(
            "profile_id",
            uuid_type,
            sa.ForeignKey("connector_profiles.profile_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("entries", json_type, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("revision_number >= 1", name="ck_connector_profile_revision_positive"),
        sa.CheckConstraint("schema_version = 1", name="ck_connector_profile_revision_schema_v1"),
        sa.UniqueConstraint(
            "profile_id",
            "revision_number",
            name="uq_connector_profile_revision_number",
        ),

        sa.UniqueConstraint(
            "profile_id",
            "revision_id",
            name="uq_connector_profile_revision_profile_identity",
        ),
    )
    op.create_index(
        "idx_connector_profile_revisions_profile_id",
        "connector_profile_revisions",
        ["profile_id"],
    )
    op.create_index(
        "idx_connector_profile_revisions_hash",
        "connector_profile_revisions",
        ["content_hash"],
    )

    op.create_table(
        "ai_connector_profile_assignments",
        sa.Column("assignment_id", uuid_type, primary_key=True),
        sa.Column(
            "user_id",
            uuid_type,
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ai_instance_id",
            uuid_type,
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            uuid_type,
            sa.ForeignKey("connector_profiles.profile_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("tracking_mode", sa.String(32), nullable=False, server_default="follow_latest"),
        sa.Column("pinned_revision_id", uuid_type, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "tracking_mode IN ('follow_latest', 'pin_revision')",
            name="ck_ai_connector_profile_assignment_tracking_mode",
        ),
        sa.CheckConstraint(
            "(tracking_mode = 'follow_latest' AND pinned_revision_id IS NULL) OR "
            "(tracking_mode = 'pin_revision' AND pinned_revision_id IS NOT NULL)",
            name="ck_ai_connector_profile_assignment_pin_contract",
        ),
        sa.UniqueConstraint(
            "ai_instance_id",
            name="uq_ai_connector_profile_assignment_ai",
        ),

        sa.ForeignKeyConstraint(
            ["profile_id", "pinned_revision_id"],
            [
                "connector_profile_revisions.profile_id",
                "connector_profile_revisions.revision_id",
            ],
            name="fk_ai_connector_profile_assignment_pinned_revision_owner",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "idx_ai_connector_profile_assignments_user_id",
        "ai_connector_profile_assignments",
        ["user_id"],
    )
    op.create_index(
        "idx_ai_connector_profile_assignments_profile_id",
        "ai_connector_profile_assignments",
        ["profile_id"],
    )

    op.create_table(
        "ai_connector_connection_bindings",
        sa.Column("binding_id", uuid_type, primary_key=True),
        sa.Column(
            "user_id",
            uuid_type,
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ai_instance_id",
            uuid_type,
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connector_id", sa.String(100), nullable=False),
        sa.Column(
            "connector_instance_id",
            uuid_type,
            sa.ForeignKey("user_connectors.connector_instance_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "ai_instance_id",
            "connector_id",
            name="uq_ai_connector_connection_binding_definition",
        ),
    )
    op.create_index(
        "idx_ai_connector_connection_bindings_user_id",
        "ai_connector_connection_bindings",
        ["user_id"],
    )
    op.create_index(
        "idx_ai_connector_connection_bindings_instance_id",
        "ai_connector_connection_bindings",
        ["connector_instance_id"],
    )

    op.create_table(
        "connector_use_site_overrides",
        sa.Column("override_id", uuid_type, primary_key=True),
        sa.Column(
            "user_id",
            uuid_type,
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ai_instance_id",
            uuid_type,
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "processor_id",
            uuid_type,
            sa.ForeignKey("processor_units.processor_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("scope_key", sa.String(255), nullable=False),
        sa.Column("connector_id", sa.String(100), nullable=False),
        sa.Column("configs", json_type, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "(scope_type = 'processor' AND scope_key = 'processor') OR "
            "(scope_type = 'node' AND scope_key LIKE 'node:%')",
            name="ck_connector_use_site_override_scope",
        ),
        sa.UniqueConstraint(
            "ai_instance_id",
            "processor_id",
            "scope_type",
            "scope_key",
            "connector_id",
            name="uq_connector_use_site_override",
        ),
    )
    op.create_index(
        "idx_connector_use_site_overrides_user_ai",
        "connector_use_site_overrides",
        ["user_id", "ai_instance_id"],
    )
    op.create_index(
        "idx_connector_use_site_overrides_processor",
        "connector_use_site_overrides",
        ["processor_id"],
    )

    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION reject_connector_profile_revision_update()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'connector_profile_revisions are immutable; create a new revision';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_connector_profile_revision_immutable
            BEFORE UPDATE ON connector_profile_revisions
            FOR EACH ROW EXECUTE FUNCTION reject_connector_profile_revision_update()
            """
        )
    elif bind.dialect.name == "sqlite":
        op.execute(_SQLITE_REVISION_TRIGGER_DDL)
        op.execute(_SQLITE_ASSIGNMENT_PIN_INSERT_TRIGGER_DDL)
        op.execute(_SQLITE_ASSIGNMENT_PIN_UPDATE_TRIGGER_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS trg_connector_profile_revision_immutable "
            "ON connector_profile_revisions"
        )
        op.execute("DROP FUNCTION IF EXISTS reject_connector_profile_revision_update()")
    elif bind.dialect.name == "sqlite":
        op.execute(f"DROP TRIGGER IF EXISTS {_SQLITE_ASSIGNMENT_PIN_UPDATE_TRIGGER_NAME}")
        op.execute(f"DROP TRIGGER IF EXISTS {_SQLITE_ASSIGNMENT_PIN_INSERT_TRIGGER_NAME}")
        op.execute(f"DROP TRIGGER IF EXISTS {_SQLITE_REVISION_TRIGGER_NAME}")

    op.drop_index("idx_connector_use_site_overrides_processor", table_name="connector_use_site_overrides")
    op.drop_index("idx_connector_use_site_overrides_user_ai", table_name="connector_use_site_overrides")
    op.drop_table("connector_use_site_overrides")

    op.drop_index(
        "idx_ai_connector_connection_bindings_instance_id",
        table_name="ai_connector_connection_bindings",
    )
    op.drop_index(
        "idx_ai_connector_connection_bindings_user_id",
        table_name="ai_connector_connection_bindings",
    )
    op.drop_table("ai_connector_connection_bindings")

    op.drop_index(
        "idx_ai_connector_profile_assignments_profile_id",
        table_name="ai_connector_profile_assignments",
    )
    op.drop_index(
        "idx_ai_connector_profile_assignments_user_id",
        table_name="ai_connector_profile_assignments",
    )
    op.drop_table("ai_connector_profile_assignments")

    op.drop_index("idx_connector_profile_revisions_hash", table_name="connector_profile_revisions")
    op.drop_index("idx_connector_profile_revisions_profile_id", table_name="connector_profile_revisions")
    op.drop_table("connector_profile_revisions")

    op.drop_index("idx_connector_profiles_user_id", table_name="connector_profiles")
    op.drop_table("connector_profiles")
