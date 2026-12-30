"""add durable Generate terminal notification retry cursor

Revision ID: 20260810_add_generate_terminal_notifications
Revises: 20260808_add_conversation_long_input_assets
Create Date: 2026-08-10
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260810_add_generate_terminal_notifications"
down_revision = "20260808_add_conversation_long_input_assets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("generate_tasks") as batch_op:
        batch_op.add_column(
            sa.Column(
                "terminal_notification_state",
                sa.String(20),
                nullable=False,
                server_default="not_required",
            )
        )
        batch_op.add_column(
            sa.Column(
                "terminal_notification_attempts",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch_op.add_column(sa.Column("terminal_notification_last_error", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("terminal_notification_claim_token", sa.String(64), nullable=True))
        batch_op.add_column(
            sa.Column("terminal_notification_next_attempt_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("terminal_notified_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_check_constraint(
            "ck_generate_tasks_terminal_notification_state",
            "terminal_notification_state IN ('not_required', 'pending', 'delivering', 'delivered', 'exhausted')",
        )
        batch_op.create_check_constraint(
            "ck_generate_tasks_terminal_notification_attempts_nonnegative",
            "terminal_notification_attempts >= 0",
        )
        batch_op.create_index(
            "ix_generate_tasks_terminal_notification_due",
            ["terminal_notification_state", "terminal_notification_next_attempt_at"],
        )


def downgrade() -> None:
    with op.batch_alter_table("generate_tasks") as batch_op:
        batch_op.drop_index("ix_generate_tasks_terminal_notification_due")
        batch_op.drop_constraint(
            "ck_generate_tasks_terminal_notification_attempts_nonnegative",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_generate_tasks_terminal_notification_state",
            type_="check",
        )
        batch_op.drop_column("terminal_notified_at")
        batch_op.drop_column("terminal_notification_next_attempt_at")
        batch_op.drop_column("terminal_notification_claim_token")
        batch_op.drop_column("terminal_notification_last_error")
        batch_op.drop_column("terminal_notification_attempts")
        batch_op.drop_column("terminal_notification_state")
