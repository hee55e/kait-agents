"""add owner-scoped conversation long-input asset registry

Revision ID: 20260808_add_conversation_long_input_assets
Revises: 20260807_add_connector_profiles
Create Date: 2026-08-08
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20260808_add_conversation_long_input_assets"
down_revision = "20260807_add_connector_profiles"
branch_labels = None
depends_on = None


def _uuid_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(36)


def upgrade() -> None:
    bind = op.get_bind()
    uuid_type = _uuid_type(bind)

    op.create_table(
        "conversation_long_input_assets",
        sa.Column("asset_id", uuid_type, primary_key=True),
        sa.Column("handle", sa.String(64), nullable=False),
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
            "session_id",
            uuid_type,
            sa.ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_message_id",
            uuid_type,
            sa.ForeignKey("chat_messages.message_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("execution_id", sa.String(128), nullable=True),
        sa.Column("turn_id", sa.String(128), nullable=True),
        sa.Column("storage_domain", sa.String(32), nullable=False, server_default="files"),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False, server_default="text/plain"),
        sa.Column("encoding", sa.String(16), nullable=False, server_default="utf-8"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("character_count", sa.Integer(), nullable=False),
        sa.Column("utf8_byte_count", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_conversation_long_input_asset_revision_positive",
        ),
        sa.CheckConstraint(
            "character_count >= 0",
            name="ck_conversation_long_input_asset_chars_nonnegative",
        ),
        sa.CheckConstraint(
            "utf8_byte_count >= 0",
            name="ck_conversation_long_input_asset_bytes_nonnegative",
        ),
        sa.CheckConstraint(
            "state IN ('active', 'retired')",
            name="ck_conversation_long_input_asset_state",
        ),
        sa.UniqueConstraint("handle", name="uq_conversation_long_input_assets_handle"),
    )
    op.create_index(
        "idx_conversation_long_input_assets_owner_session",
        "conversation_long_input_assets",
        ["user_id", "session_id", "created_at"],
    )
    op.create_index(
        "idx_conversation_long_input_assets_owner_ai",
        "conversation_long_input_assets",
        ["user_id", "ai_instance_id"],
    )
    op.create_index(
        "idx_conversation_long_input_assets_source_message",
        "conversation_long_input_assets",
        ["source_message_id"],
    )
    op.create_index(
        "idx_conversation_long_input_assets_content_hash",
        "conversation_long_input_assets",
        ["content_sha256"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_conversation_long_input_assets_content_hash",
        table_name="conversation_long_input_assets",
    )
    op.drop_index(
        "idx_conversation_long_input_assets_source_message",
        table_name="conversation_long_input_assets",
    )
    op.drop_index(
        "idx_conversation_long_input_assets_owner_ai",
        table_name="conversation_long_input_assets",
    )
    op.drop_index(
        "idx_conversation_long_input_assets_owner_session",
        table_name="conversation_long_input_assets",
    )
    op.drop_table("conversation_long_input_assets")
