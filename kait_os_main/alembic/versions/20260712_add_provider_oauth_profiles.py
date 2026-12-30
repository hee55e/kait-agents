"""add provider OAuth profile metadata

Revision ID: 20260712_add_provider_oauth_profiles
Revises: 20260703_add_ai_instance_motion_avatar
Create Date: 2026-07-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260712_add_provider_oauth_profiles"
down_revision = "20260703_add_ai_instance_motion_avatar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_oauth_profiles",
        sa.Column("oauth_profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("auth_mode", sa.String(length=120), server_default="oauth", nullable=False),
        sa.Column("profile_id", sa.String(length=128), server_default="default", nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("provider_account_id", sa.String(length=255), nullable=True),
        sa.Column("provider_email", sa.String(length=320), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("priority", sa.Integer(), server_default="100", nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("last_connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("oauth_profile_id"),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "profile_id",
            name="uq_provider_oauth_profiles_identity",
        ),
    )
    op.create_index(
        "idx_provider_oauth_profiles_user_provider",
        "provider_oauth_profiles",
        ["user_id", "provider"],
    )
    op.create_index(
        "idx_provider_oauth_profiles_enabled",
        "provider_oauth_profiles",
        ["enabled"],
    )


def downgrade() -> None:
    op.drop_index("idx_provider_oauth_profiles_enabled", table_name="provider_oauth_profiles")
    op.drop_index("idx_provider_oauth_profiles_user_provider", table_name="provider_oauth_profiles")
    op.drop_table("provider_oauth_profiles")
