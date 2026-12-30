"""add canonical AI instance active lifecycle state

Revision ID: 20260821_add_ai_instance_is_active
Revises: 20260820_add_session_runnable_slots
Create Date: 2026-08-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260821_add_ai_instance_is_active"
down_revision = "20260820_add_session_runnable_slots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_instances", sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ))
    op.create_index("ix_ai_instances_is_active", "ai_instances", ["is_active"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_ai_instances_is_active", table_name="ai_instances")
    op.drop_column("ai_instances", "is_active")
