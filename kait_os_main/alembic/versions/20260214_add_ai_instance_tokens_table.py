"""add ai_instance_tokens table for AI-bound runtime identity

Revision ID: 20260214_add_ai_instance_tokens
Revises: 20260214_add_user_tool_templates
Create Date: 2026-02-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260214_add_ai_instance_tokens"
down_revision = "20260214_add_user_tool_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_instance_tokens",
        sa.Column("token_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_prefix", sa.String(length=20), nullable=False),
        sa.Column("token_hash", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("usage_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_id"),
    )
    op.create_index("ix_ai_instance_tokens_user_id", "ai_instance_tokens", ["user_id"])
    op.create_index("ix_ai_instance_tokens_ai_instance_id", "ai_instance_tokens", ["ai_instance_id"])
    op.create_index("ix_ai_instance_tokens_token_prefix", "ai_instance_tokens", ["token_prefix"])
    op.create_index("ix_ai_instance_tokens_active", "ai_instance_tokens", ["is_active"])


def downgrade() -> None:
    op.drop_index("ix_ai_instance_tokens_active", table_name="ai_instance_tokens")
    op.drop_index("ix_ai_instance_tokens_token_prefix", table_name="ai_instance_tokens")
    op.drop_index("ix_ai_instance_tokens_ai_instance_id", table_name="ai_instance_tokens")
    op.drop_index("ix_ai_instance_tokens_user_id", table_name="ai_instance_tokens")
    op.drop_table("ai_instance_tokens")
