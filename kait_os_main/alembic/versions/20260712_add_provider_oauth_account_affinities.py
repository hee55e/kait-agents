"""add provider OAuth account affinities

Revision ID: 20260712_add_provider_oauth_account_affinities
Revises: 20260712_add_provider_oauth_selection_cursors
Create Date: 2026-07-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260712_add_provider_oauth_account_affinities"
down_revision = "20260712_add_provider_oauth_selection_cursors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_oauth_account_affinities",
        sa.Column("affinity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("auth_mode", sa.String(length=120), server_default="oauth", nullable=False),
        sa.Column("model", sa.String(length=255), server_default="", nullable=False),
        sa.Column("policy_key", sa.String(length=255), server_default="default", nullable=False),
        sa.Column("scope_type", sa.String(length=40), nullable=False),
        sa.Column("scope_id", sa.String(length=512), nullable=False),
        sa.Column("profile_id", sa.String(length=120), nullable=False),
        sa.Column("oauth_profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider_account_id", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("affinity_id"),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "model",
            "policy_key",
            "scope_type",
            "scope_id",
            name="uq_provider_oauth_account_affinity_scope",
        ),
    )
    op.create_index(
        "idx_provider_oauth_account_affinity_scope",
        "provider_oauth_account_affinities",
        ["user_id", "provider", "auth_mode", "scope_type", "scope_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_provider_oauth_account_affinity_scope",
        table_name="provider_oauth_account_affinities",
    )
    op.drop_table("provider_oauth_account_affinities")
