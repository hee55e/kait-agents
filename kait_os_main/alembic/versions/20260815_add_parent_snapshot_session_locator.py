"""add Parent-session snapshot lifecycle locator

Revision ID: 20260815_add_parent_snapshot_session_locator
Revises: 20260815_add_managed_restart_operations
Create Date: 2026-08-15
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import UUIDType


revision = "20260815_add_parent_snapshot_session_locator"
down_revision = "20260815_add_managed_restart_operations"
branch_labels = None
depends_on = None


_INDEX_NAME = "ix_execution_states_parent_snapshot_lifecycle"


def upgrade() -> None:
    op.add_column(
        "execution_states",
        sa.Column("parent_snapshot_session_id", UUIDType(), nullable=True),
    )
    op.create_index(
        _INDEX_NAME,
        "execution_states",
        ["user_id", "parent_snapshot_session_id", "execution_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(_INDEX_NAME, table_name="execution_states")
    op.drop_column("execution_states", "parent_snapshot_session_id")
