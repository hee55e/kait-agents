"""add durable shell command ledger tables

Revision ID: 20260416_add_shell_command_ledger
Revises: 20260415_add_token_ledger_entry_key
Create Date: 2026-04-16 20:40:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260416_add_shell_command_ledger"
down_revision = "20260415_add_token_ledger_entry_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shell_command_states",
        sa.Column("command_id", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=True),
        sa.Column("session_id", sa.String(length=255), nullable=True),
        sa.Column("ai_instance_id", sa.String(length=255), nullable=True),
        sa.Column("tool_name", sa.String(length=80), nullable=False, server_default="shell"),
        sa.Column("action", sa.String(length=40), nullable=False, server_default="run"),
        sa.Column("command_text", sa.Text(), nullable=True),
        sa.Column("cwd", sa.Text(), nullable=True),
        sa.Column("requested_cwd", sa.Text(), nullable=True),
        sa.Column("effective_cwd", sa.Text(), nullable=True),
        sa.Column("profile", sa.String(length=80), nullable=True),
        sa.Column("platform", sa.String(length=40), nullable=True),
        sa.Column("encoding_hint", sa.String(length=80), nullable=True),
        sa.Column("command_hint", sa.Text(), nullable=True),
        sa.Column("process_pid", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("command_success", sa.Boolean(), nullable=True),
        sa.Column("terminated_by_user", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("timed_out", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("owner_instance_id", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("capture_path", sa.Text(), nullable=True),
        sa.Column("capture_error", sa.Text(), nullable=True),
        sa.Column("shell_classification", sa.JSON(), nullable=True),
        sa.Column("shell_validation", sa.JSON(), nullable=True),
        sa.Column("shell_ui", sa.JSON(), nullable=True),
        sa.Column("stdout_tail", sa.Text(), nullable=True),
        sa.Column("stderr_tail", sa.Text(), nullable=True),
        sa.Column("seq_next", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("base_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("command_id"),
    )
    op.create_index("ix_shell_command_states_user_id", "shell_command_states", ["user_id"])
    op.create_index("ix_shell_command_states_session_id", "shell_command_states", ["session_id"])
    op.create_index("ix_shell_command_states_ai_instance_id", "shell_command_states", ["ai_instance_id"])
    op.create_index("ix_shell_command_states_status", "shell_command_states", ["status"])
    op.create_index("ix_shell_command_states_owner_instance_id", "shell_command_states", ["owner_instance_id"])
    op.create_index("ix_shell_command_states_lease_expires_at", "shell_command_states", ["lease_expires_at"])
    op.create_index("ix_shell_command_states_started_at", "shell_command_states", ["started_at"])
    op.create_index("ix_shell_command_states_finished_at", "shell_command_states", ["finished_at"])
    op.create_index("ix_shell_command_states_created_at", "shell_command_states", ["created_at"])
    op.create_index("ix_shell_command_states_updated_at", "shell_command_states", ["updated_at"])
    op.create_index("ix_shell_command_states_session_status", "shell_command_states", ["session_id", "status"])
    op.create_index("ix_shell_command_states_owner_status", "shell_command_states", ["owner_instance_id", "status"])
    op.create_index("ix_shell_command_states_user_created", "shell_command_states", ["user_id", "created_at"])

    op.create_table(
        "shell_command_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("command_id", sa.String(length=255), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("stream", sa.String(length=16), nullable=True),
        sa.Column("chunk", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("command_id", "seq", name="uq_shell_command_events_command_seq"),
    )
    op.create_index("ix_shell_command_events_command_id", "shell_command_events", ["command_id"])
    op.create_index("ix_shell_command_events_created_at", "shell_command_events", ["created_at"])
    op.create_index(
        "ix_shell_command_events_command_created",
        "shell_command_events",
        ["command_id", "created_at"],
    )
    op.create_index(
        "ix_shell_command_events_command_event_created",
        "shell_command_events",
        ["command_id", "event_type", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("shell_command_events")
    op.drop_table("shell_command_states")
