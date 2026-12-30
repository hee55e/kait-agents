"""add provider OAuth runtime health state

Revision ID: 20260712_add_provider_oauth_runtime_states
Revises: 20260712_add_provider_oauth_profiles
Create Date: 2026-07-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260712_add_provider_oauth_runtime_states"
down_revision = "20260712_add_provider_oauth_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_oauth_runtime_states",
        sa.Column("runtime_state_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("auth_mode", sa.String(length=120), server_default="oauth", nullable=False),
        sa.Column("profile_id", sa.String(length=128), server_default="default", nullable=False),
        sa.Column("terminal_status", sa.String(length=32), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=160), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("success_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("backoff_level", sa.Integer(), server_default="0", nullable=False),
        sa.Column("model_states", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("recent_request_buckets", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("runtime_state_id"),
        sa.UniqueConstraint(
            "user_id", "provider", "auth_mode", "profile_id", name="uq_provider_oauth_runtime_identity"
        ),
    )
    op.create_index(
        "idx_provider_oauth_runtime_user_provider",
        "provider_oauth_runtime_states",
        ["user_id", "provider"],
    )
    op.create_index(
        "idx_provider_oauth_runtime_cooldown",
        "provider_oauth_runtime_states",
        ["cooldown_until"],
    )
    op.create_index(
        "idx_provider_oauth_runtime_terminal",
        "provider_oauth_runtime_states",
        ["terminal_status"],
    )


def downgrade() -> None:
    op.drop_index("idx_provider_oauth_runtime_terminal", table_name="provider_oauth_runtime_states")
    op.drop_index("idx_provider_oauth_runtime_cooldown", table_name="provider_oauth_runtime_states")
    op.drop_index("idx_provider_oauth_runtime_user_provider", table_name="provider_oauth_runtime_states")
    op.drop_table("provider_oauth_runtime_states")
