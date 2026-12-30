"""add user_skills table for Skill owner contract

Revision ID: 20260419_add_user_skills_table
Revises: 20260418_add_custom_templates_table
Create Date: 2026-04-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260419_add_user_skills_table"
down_revision = "20260418_add_custom_templates_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_skills",
        sa.Column("skill_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("when_to_use", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=160), nullable=False, server_default="custom"),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("frontmatter", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_kind", sa.String(length=64), nullable=False, server_default="user"),
        sa.Column("source_ref", sa.String(length=500), nullable=True),
        sa.Column("version", sa.String(length=64), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("usage_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("skill_id"),
        sa.UniqueConstraint("user_id", "name", name="uq_user_skills_user_name"),
    )
    op.create_index("idx_user_skills_user_id", "user_skills", ["user_id"])
    op.create_index("idx_user_skills_source_kind", "user_skills", ["source_kind"])
    op.create_index("idx_user_skills_category", "user_skills", ["category"])
    op.create_index("idx_user_skills_is_active", "user_skills", ["is_active"])


def downgrade() -> None:
    op.drop_index("idx_user_skills_is_active", table_name="user_skills")
    op.drop_index("idx_user_skills_category", table_name="user_skills")
    op.drop_index("idx_user_skills_source_kind", table_name="user_skills")
    op.drop_index("idx_user_skills_user_id", table_name="user_skills")
    op.drop_table("user_skills")
