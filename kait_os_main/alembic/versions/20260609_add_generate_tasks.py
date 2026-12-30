"""add GenerateTask durable task ledger

Revision ID: 20260609_add_generate_tasks
Revises: 20260506_add_corpus_context_projection
Create Date: 2026-06-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260609_add_generate_tasks"
down_revision = "20260506_add_corpus_context_projection"
branch_labels = None
depends_on = None


_JSONB = postgresql.JSONB(astext_type=sa.Text())
_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "generate_tasks",
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("session_id", _UUID, nullable=True),
        sa.Column("ai_instance_id", _UUID, nullable=True),
        sa.Column("execution_id", _UUID, nullable=True),
        sa.Column("scope", sa.String(length=40), nullable=False, server_default="user"),
        sa.Column("scope_key", sa.String(length=255), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=False, server_default="accepted"),
        sa.Column("status_reason", sa.String(length=120), nullable=True),
        sa.Column("status_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("from_modality", sa.String(length=30), nullable=False),
        sa.Column("to_modality", sa.String(length=30), nullable=False),
        sa.Column("transform", sa.String(length=80), nullable=False),
        sa.Column("binding_set_ref", sa.String(length=255), nullable=True),
        sa.Column("binding_snapshot", _JSONB, nullable=True, server_default=sa.text("'{}'::jsonb")),
        sa.Column("selected_engine_id", sa.String(length=255), nullable=True),
        sa.Column("route_id", sa.String(length=255), nullable=True),
        sa.Column("target_type", sa.String(length=80), nullable=True),
        sa.Column("target_ref", sa.String(length=255), nullable=True),
        sa.Column("dependency_manual_name", sa.String(length=255), nullable=True),
        sa.Column("route_snapshot", _JSONB, nullable=True, server_default=sa.text("'{}'::jsonb")),
        sa.Column("request_payload", _JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_snapshot", _JSONB, nullable=True, server_default=sa.text("'[]'::jsonb")),
        sa.Column("mapped_args_snapshot", _JSONB, nullable=True, server_default=sa.text("'{}'::jsonb")),
        sa.Column("provider_task", _JSONB, nullable=True, server_default=sa.text("'{}'::jsonb")),
        sa.Column("provider_status", sa.String(length=120), nullable=True),
        sa.Column("provider_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_provider_payload", _JSONB, nullable=True),
        sa.Column("result_payload", _JSONB, nullable=True),
        sa.Column("result_digest", _JSONB, nullable=True),
        sa.Column("error_info", _JSONB, nullable=True),
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("retry_of_task_id", _UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("materializing_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["execution_id"], ["execution_states.execution_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["retry_of_task_id"], ["generate_tasks.task_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("task_id"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_generate_tasks_user_idempotency"),
    )

    op.create_index("ix_generate_tasks_user_id", "generate_tasks", ["user_id"])
    op.create_index("ix_generate_tasks_session_id", "generate_tasks", ["session_id"])
    op.create_index("ix_generate_tasks_ai_instance_id", "generate_tasks", ["ai_instance_id"])
    op.create_index("ix_generate_tasks_execution_id", "generate_tasks", ["execution_id"])
    op.create_index("ix_generate_tasks_scope_key", "generate_tasks", ["scope_key"])
    op.create_index("ix_generate_tasks_status", "generate_tasks", ["status"])
    op.create_index("ix_generate_tasks_transform", "generate_tasks", ["transform"])
    op.create_index("ix_generate_tasks_route_id", "generate_tasks", ["route_id"])
    op.create_index("ix_generate_tasks_provider_status", "generate_tasks", ["provider_status"])
    op.create_index("ix_generate_tasks_user_created", "generate_tasks", ["user_id", "created_at"])
    op.create_index("ix_generate_tasks_user_status_created", "generate_tasks", ["user_id", "status", "created_at"])
    op.create_index("ix_generate_tasks_scope_status_created", "generate_tasks", ["scope_key", "status", "created_at"])
    op.create_index("ix_generate_tasks_session_status_created", "generate_tasks", ["session_id", "status", "created_at"])
    op.create_index("ix_generate_tasks_route_created", "generate_tasks", ["route_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_generate_tasks_route_created", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_session_status_created", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_scope_status_created", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_user_status_created", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_user_created", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_provider_status", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_route_id", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_transform", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_status", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_scope_key", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_execution_id", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_ai_instance_id", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_session_id", table_name="generate_tasks")
    op.drop_index("ix_generate_tasks_user_id", table_name="generate_tasks")
    op.drop_table("generate_tasks")
