"""add governance mode assignment and decision tables

Revision ID: 20260423_add_governance_mode_tables
Revises: 20260419_add_user_skills_table
Create Date: 2026-04-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260423_add_governance_mode_tables"
down_revision = "20260419_add_user_skills_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "governance_mode_assignments",
        sa.Column("assignment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("scope_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mode_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("target_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("actor_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("context_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("decision_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("guard_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("assignment_id"),
        sa.UniqueConstraint(
            "user_id",
            "scope_type",
            "scope_id",
            "mode_id",
            name="uq_governance_assignments_user_scope_mode",
        ),
    )
    op.create_index("ix_governance_mode_assignments_user_id", "governance_mode_assignments", ["user_id"])
    op.create_index("ix_governance_mode_assignments_scope_id", "governance_mode_assignments", ["scope_id"])
    op.create_index("ix_governance_mode_assignments_mode_id", "governance_mode_assignments", ["mode_id"])
    op.create_index("idx_governance_assignments_user_scope", "governance_mode_assignments", ["user_id", "scope_type", "scope_id"])
    op.create_index("idx_governance_assignments_mode_enabled", "governance_mode_assignments", ["mode_id", "enabled"])

    op.create_table(
        "governance_mode_decisions",
        sa.Column("decision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("assignment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mode_id", sa.String(length=64), nullable=False),
        sa.Column("target_ai_instance_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mode_ai_instance_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trigger_type", sa.String(length=80), nullable=False),
        sa.Column("trigger_ref", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("message_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("cycle_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="decided"),
        sa.Column("raw_output", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_info", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["assignment_id"], ["governance_mode_assignments.assignment_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mode_ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("decision_id"),
    )
    op.create_index("ix_governance_mode_decisions_assignment_id", "governance_mode_decisions", ["assignment_id"])
    op.create_index("ix_governance_mode_decisions_user_id", "governance_mode_decisions", ["user_id"])
    op.create_index("ix_governance_mode_decisions_session_id", "governance_mode_decisions", ["session_id"])
    op.create_index("ix_governance_mode_decisions_mode_id", "governance_mode_decisions", ["mode_id"])
    op.create_index("ix_governance_mode_decisions_target_ai_instance_id", "governance_mode_decisions", ["target_ai_instance_id"])
    op.create_index("ix_governance_mode_decisions_mode_ai_instance_id", "governance_mode_decisions", ["mode_ai_instance_id"])
    op.create_index("idx_governance_decisions_session_created", "governance_mode_decisions", ["session_id", "created_at"])
    op.create_index("idx_governance_decisions_assignment_created", "governance_mode_decisions", ["assignment_id", "created_at"])
    op.create_index("idx_governance_decisions_target_created", "governance_mode_decisions", ["target_ai_instance_id", "created_at"])
    op.create_index("idx_governance_decisions_mode_action_created", "governance_mode_decisions", ["mode_id", "action", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_governance_decisions_mode_action_created", table_name="governance_mode_decisions")
    op.drop_index("idx_governance_decisions_target_created", table_name="governance_mode_decisions")
    op.drop_index("idx_governance_decisions_assignment_created", table_name="governance_mode_decisions")
    op.drop_index("idx_governance_decisions_session_created", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_mode_ai_instance_id", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_target_ai_instance_id", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_mode_id", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_session_id", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_user_id", table_name="governance_mode_decisions")
    op.drop_index("ix_governance_mode_decisions_assignment_id", table_name="governance_mode_decisions")
    op.drop_table("governance_mode_decisions")

    op.drop_index("idx_governance_assignments_mode_enabled", table_name="governance_mode_assignments")
    op.drop_index("idx_governance_assignments_user_scope", table_name="governance_mode_assignments")
    op.drop_index("ix_governance_mode_assignments_mode_id", table_name="governance_mode_assignments")
    op.drop_index("ix_governance_mode_assignments_scope_id", table_name="governance_mode_assignments")
    op.drop_index("ix_governance_mode_assignments_user_id", table_name="governance_mode_assignments")
    op.drop_table("governance_mode_assignments")
