"""add custom_templates table for template catalog phase 2

Revision ID: 20260418_add_custom_templates_table
Revises: 20260417_add_dashboard_activity_cover_index
Create Date: 2026-04-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260418_add_custom_templates_table"
down_revision = "20260417_add_dashboard_activity_cover_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "custom_templates",
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("family", sa.String(length=64), nullable=False),
        sa.Column("slug", sa.String(length=160), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=160), nullable=False, server_default="general"),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("payload_schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_kind", sa.String(length=64), nullable=True),
        sa.Column("source_ref", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("template_id"),
        sa.UniqueConstraint("user_id", "family", "slug", name="uq_custom_templates_user_family_slug"),
    )
    op.create_index("idx_custom_templates_user_id", "custom_templates", ["user_id"])
    op.create_index("idx_custom_templates_family", "custom_templates", ["family"])
    op.create_index("idx_custom_templates_status", "custom_templates", ["status"])
    op.create_index("idx_custom_templates_category", "custom_templates", ["category"])


def downgrade() -> None:
    op.drop_index("idx_custom_templates_category", table_name="custom_templates")
    op.drop_index("idx_custom_templates_status", table_name="custom_templates")
    op.drop_index("idx_custom_templates_family", table_name="custom_templates")
    op.drop_index("idx_custom_templates_user_id", table_name="custom_templates")
    op.drop_table("custom_templates")
