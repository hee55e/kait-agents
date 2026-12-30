"""add social auth mapping/state tables

Revision ID: 20260214_add_social_auth_tables
Revises: 20260214_add_user_tool_templates
Create Date: 2026-02-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260214_add_social_auth_tables"
down_revision = "20260214_add_user_tool_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_oauth_accounts",
        sa.Column("oauth_account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("provider_subject", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("profile_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("oauth_account_id"),
        sa.UniqueConstraint("provider", "provider_subject", name="uq_user_oauth_accounts_provider_subject"),
        sa.UniqueConstraint("user_id", "provider", name="uq_user_oauth_accounts_user_provider"),
    )
    op.create_index("idx_user_oauth_accounts_user_id", "user_oauth_accounts", ["user_id"])
    op.create_index("idx_user_oauth_accounts_provider", "user_oauth_accounts", ["provider"])
    op.create_index("idx_user_oauth_accounts_email", "user_oauth_accounts", ["email"])

    op.create_table(
        "auth_oauth_states",
        sa.Column("oauth_state_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("state_token", sa.String(length=255), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("intent", sa.String(length=32), nullable=False, server_default="link"),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("code_verifier", sa.Text(), nullable=True),
        sa.Column("nonce", sa.String(length=255), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("state_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("oauth_state_id"),
        sa.UniqueConstraint("state_token", name="uq_auth_oauth_states_state_token"),
    )
    op.create_index("idx_auth_oauth_states_provider", "auth_oauth_states", ["provider"])
    op.create_index("idx_auth_oauth_states_expires_at", "auth_oauth_states", ["expires_at"])
    op.create_index("idx_auth_oauth_states_consumed_at", "auth_oauth_states", ["consumed_at"])


def downgrade() -> None:
    op.drop_index("idx_auth_oauth_states_consumed_at", table_name="auth_oauth_states")
    op.drop_index("idx_auth_oauth_states_expires_at", table_name="auth_oauth_states")
    op.drop_index("idx_auth_oauth_states_provider", table_name="auth_oauth_states")
    op.drop_table("auth_oauth_states")

    op.drop_index("idx_user_oauth_accounts_email", table_name="user_oauth_accounts")
    op.drop_index("idx_user_oauth_accounts_provider", table_name="user_oauth_accounts")
    op.drop_index("idx_user_oauth_accounts_user_id", table_name="user_oauth_accounts")
    op.drop_table("user_oauth_accounts")

