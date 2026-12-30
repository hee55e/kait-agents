"""add shell_command_states.shell_sandbox column

Revision ID: 20260417_add_shell_command_sandbox_column
Revises: 20260416_add_shell_command_ledger
Create Date: 2026-04-17 10:45:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260417_add_shell_command_sandbox_column"
down_revision = "20260416_add_shell_command_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("shell_command_states", sa.Column("shell_sandbox", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("shell_command_states", "shell_sandbox")
