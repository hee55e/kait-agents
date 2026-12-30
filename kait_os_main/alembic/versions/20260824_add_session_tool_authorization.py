"""add revisioned per-session tool authorization overrides

Revision ID: 20260824_session_tool_authorization
Revises: 20260822_add_ai_network_native_batch
Create Date: 2026-08-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import JSONType, UUIDType


revision = "20260824_session_tool_authorization"
down_revision = "20260822_add_ai_network_native_batch"
branch_labels = None
depends_on = None


_TABLE = "chat_session_tool_authorization_overrides"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("session_id", UUIDType(), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("revision", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("rules", JSONType(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("updated_by_user_id", UUIDType(), nullable=False),
        sa.CheckConstraint(
            "schema_version = 1",
            name="ck_session_tool_authorization_schema_v1",
        ),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_session_tool_authorization_revision_positive",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["chat_sessions.session_id"],
            name="fk_session_tool_authorization_session",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.user_id"],
            name="fk_session_tool_authorization_updated_by",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("session_id"),
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
