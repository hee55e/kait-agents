"""add world_binding_sets table for user-owned WORLD binding artifacts

Revision ID: 20260609_add_world_binding_sets_table
Revises: 20260609_add_generate_tasks
Create Date: 2026-06-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260609_add_world_binding_sets_table"
down_revision = "20260609_add_generate_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "world_binding_sets",
        sa.Column("binding_set_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "bindings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("binding_set_id"),
        sa.UniqueConstraint("user_id", "name", name="uq_world_binding_sets_user_name"),
    )

    op.create_index("idx_world_binding_sets_user_id", "world_binding_sets", ["user_id"])
    op.create_index("idx_world_binding_sets_is_default", "world_binding_sets", ["is_default"])


def downgrade() -> None:
    op.drop_index("idx_world_binding_sets_is_default", table_name="world_binding_sets")
    op.drop_index("idx_world_binding_sets_user_id", table_name="world_binding_sets")
    op.drop_table("world_binding_sets")
