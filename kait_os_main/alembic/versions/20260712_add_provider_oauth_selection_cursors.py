"""add provider OAuth selection cursors

Revision ID: 20260712_add_provider_oauth_selection_cursors
Revises: 20260712_add_provider_oauth_runtime_states
Create Date: 2026-07-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260712_add_provider_oauth_selection_cursors"
down_revision = "20260712_add_provider_oauth_runtime_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_oauth_selection_cursors",
        sa.Column("cursor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("auth_mode", sa.String(length=120), server_default="oauth", nullable=False),
        sa.Column("model", sa.String(length=255), server_default="", nullable=False),
        sa.Column("policy_key", sa.String(length=255), server_default="default", nullable=False),
        sa.Column("next_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("cursor_id"),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "model",
            "policy_key",
            name="uq_provider_oauth_selection_cursor_scope",
        ),
    )
    op.create_index(
        "idx_provider_oauth_selection_cursor_scope",
        "provider_oauth_selection_cursors",
        ["user_id", "provider", "auth_mode", "model"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_provider_oauth_selection_cursor_scope",
        table_name="provider_oauth_selection_cursors",
    )
    op.drop_table("provider_oauth_selection_cursors")
