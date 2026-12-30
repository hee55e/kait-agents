"""add shell process tree identity columns

Revision ID: 20260617_add_shell_process_tree_identity
Revises: 20260609_add_world_binding_sets_table
Create Date: 2026-06-17 06:16:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260617_add_shell_process_tree_identity"
down_revision = "20260609_add_world_binding_sets_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("shell_command_states", sa.Column("process_identity", sa.JSON(), nullable=True))
    op.add_column("shell_command_states", sa.Column("process_tree", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("shell_command_states", "process_tree")
    op.drop_column("shell_command_states", "process_identity")
