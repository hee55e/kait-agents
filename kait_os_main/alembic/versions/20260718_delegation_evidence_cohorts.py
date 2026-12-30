"""add durable delegation evidence cohorts and slots

Revision ID: 20260718_delegation_evidence_cohorts
Revises: 20260716_execution_restart_lease
Create Date: 2026-07-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260718_delegation_evidence_cohorts"
down_revision = "20260716_execution_restart_lease"
branch_labels = None
depends_on = None


_UUID = sa.CHAR(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
_JSON = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()),
    "postgresql",
)


def upgrade() -> None:
    op.create_table(
        "delegation_evidence_cohorts",
        sa.Column("cohort_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("parent_session_id", _UUID, nullable=False),
        sa.Column("parent_execution_id", _UUID, nullable=False),
        sa.Column("parent_ai_instance_id", _UUID, nullable=False),
        sa.Column("required_slot_ids", _JSON, nullable=False),
        sa.Column("completion_policy", sa.String(length=40), nullable=False),
        sa.Column("evidence_state", sa.String(length=40), nullable=False),
        sa.Column("contradiction_state", sa.String(length=40), nullable=False),
        sa.Column("synthesis_status", sa.String(length=40), nullable=False),
        sa.Column("synthesis_revision", sa.Integer(), nullable=False),
        sa.Column("synthesis_execution_id", _UUID, nullable=True),
        sa.Column("synthesis_error", _JSON, nullable=True),
        sa.Column("integrated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "completion_policy IN ('all_terminal')",
            name="ck_delegation_evidence_cohorts_completion_policy",
        ),
        sa.CheckConstraint(
            "evidence_state IN ('incomplete', 'collected', 'ready', 'inconsistent')",
            name="ck_delegation_evidence_cohorts_evidence_state",
        ),
        sa.CheckConstraint(
            "contradiction_state IN ('unchecked', 'resolved', 'unresolved')",
            name="ck_delegation_evidence_cohorts_contradiction_state",
        ),
        sa.CheckConstraint(
            "synthesis_status IN ('pending', 'claimed', 'integrated', 'failed')",
            name="ck_delegation_evidence_cohorts_synthesis_status",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_execution_id"], ["execution_states.execution_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("cohort_id"),
        sa.UniqueConstraint("synthesis_execution_id"),
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_user_id",
        "delegation_evidence_cohorts",
        ["user_id"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_parent_session_id",
        "delegation_evidence_cohorts",
        ["parent_session_id"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_parent_execution_id",
        "delegation_evidence_cohorts",
        ["parent_execution_id"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_parent_ai_instance_id",
        "delegation_evidence_cohorts",
        ["parent_ai_instance_id"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_evidence_state",
        "delegation_evidence_cohorts",
        ["evidence_state"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_synthesis_status",
        "delegation_evidence_cohorts",
        ["synthesis_status"],
    )
    op.create_index(
        "ix_delegation_evidence_cohorts_session_state",
        "delegation_evidence_cohorts",
        ["user_id", "parent_session_id", "evidence_state", "synthesis_status"],
    )

    op.create_table(
        "delegation_evidence_slots",
        sa.Column("cohort_id", _UUID, nullable=False),
        sa.Column("slot_id", sa.String(length=120), nullable=False),
        sa.Column("ticket_id", _UUID, nullable=False),
        sa.Column("worker_ai_id", _UUID, nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=40), nullable=False),
        sa.Column("worker_status", sa.String(length=50), nullable=True),
        sa.Column("result_digest", sa.String(length=128), nullable=True),
        sa.Column("result_ssot", _JSON, nullable=True),
        sa.Column("evidence_payload", _JSON, nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'reported', 'validated', 'rejected', 'unavailable')",
            name="ck_delegation_evidence_slots_state",
        ),
        sa.ForeignKeyConstraint(
            ["cohort_id"],
            ["delegation_evidence_cohorts.cohort_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["ticket_id"], ["execution_states.execution_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worker_ai_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("cohort_id", "slot_id"),
        sa.UniqueConstraint("ticket_id", name="uq_delegation_evidence_slots_ticket_id"),
    )
    op.create_index(
        "ix_delegation_evidence_slots_state",
        "delegation_evidence_slots",
        ["state"],
    )
    op.create_index(
        "ix_delegation_evidence_slots_cohort_state",
        "delegation_evidence_slots",
        ["cohort_id", "required", "state"],
    )


def downgrade() -> None:
    op.drop_index("ix_delegation_evidence_slots_cohort_state", table_name="delegation_evidence_slots")
    op.drop_index("ix_delegation_evidence_slots_state", table_name="delegation_evidence_slots")
    op.drop_table("delegation_evidence_slots")

    op.drop_index("ix_delegation_evidence_cohorts_session_state", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_synthesis_status", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_evidence_state", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_parent_ai_instance_id", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_parent_execution_id", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_parent_session_id", table_name="delegation_evidence_cohorts")
    op.drop_index("ix_delegation_evidence_cohorts_user_id", table_name="delegation_evidence_cohorts")
    op.drop_table("delegation_evidence_cohorts")
