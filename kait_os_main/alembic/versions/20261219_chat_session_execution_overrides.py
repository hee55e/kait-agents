"""add revisioned per-session execution overrides (model, effort, approval mode)

Revision ID: 20261219_chat_session_execution_overrides
Revises: 20261218_chat_session_harness_threads
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import UUIDType


revision = "20261219_chat_session_execution_overrides"
down_revision = "20261218_chat_session_harness_threads"
branch_labels = None
depends_on = None


_TABLE = "chat_session_execution_overrides"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("session_id", UUIDType(), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("revision", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("effort", sa.Text(), nullable=True),
        sa.Column("approval_mode", sa.Text(), nullable=True),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("updated_by_user_id", UUIDType(), nullable=False),
        sa.CheckConstraint(
            "schema_version = 1",
            name="ck_session_execution_override_schema_v1",
        ),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_session_execution_override_revision_positive",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["chat_sessions.session_id"],
            name="fk_session_execution_override_session",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.user_id"],
            name="fk_session_execution_override_updated_by",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("session_id"),
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
