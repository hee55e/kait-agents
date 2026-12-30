"""add user_tool_templates table for tool browser playlists

Revision ID: 20260214_add_user_tool_templates
Revises: 20260213_normalize_metadata_contracts
Create Date: 2026-02-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260214_add_user_tool_templates"
down_revision = "20260213_normalize_metadata_contracts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_tool_templates",
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("category", sa.String(length=120), nullable=False, server_default="general"),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("tool_names", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("template_id"),
        sa.UniqueConstraint("user_id", "name", name="uq_user_tool_templates_user_name"),
    )
    op.create_index("idx_user_tool_templates_user_id", "user_tool_templates", ["user_id"])
    op.create_index("idx_user_tool_templates_category", "user_tool_templates", ["category"])
    op.create_index("idx_user_tool_templates_is_active", "user_tool_templates", ["is_active"])


def downgrade() -> None:
    op.drop_index("idx_user_tool_templates_is_active", table_name="user_tool_templates")
    op.drop_index("idx_user_tool_templates_category", table_name="user_tool_templates")
    op.drop_index("idx_user_tool_templates_user_id", table_name="user_tool_templates")
    op.drop_table("user_tool_templates")
