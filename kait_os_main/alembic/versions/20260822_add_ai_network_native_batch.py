"""add native AI Network batch collection lifecycle

Revision ID: 20260822_add_ai_network_native_batch
Revises: 20260822_add_skill_authorship
Create Date: 2026-08-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import JSONType, UUIDType


revision = "20260822_add_ai_network_native_batch"
down_revision = "20260822_add_skill_authorship"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("delegation_evidence_cohorts") as batch_op:
        batch_op.add_column(
            sa.Column("completion_owner", sa.String(length=40), nullable=False, server_default="synthesis")
        )
        batch_op.add_column(
            sa.Column(
                "collection_status",
                sa.String(length=40),
                nullable=False,
                server_default="not_applicable",
            )
        )
        batch_op.add_column(sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_check_constraint(
            "ck_delegation_evidence_cohorts_completion_owner",
            "completion_owner IN ('synthesis', 'manual_collection')",
        )
        batch_op.create_check_constraint(
            "ck_delegation_evidence_cohorts_collection_status",
            "collection_status IN ('not_applicable', 'pending', 'collected')",
        )
        batch_op.create_index(
            "ix_delegation_evidence_cohorts_collection_status",
            ["collection_status"],
        )

    with op.batch_alter_table("delegation_evidence_slots") as batch_op:
        batch_op.alter_column("ticket_id", existing_type=UUIDType(), nullable=True)
        batch_op.add_column(sa.Column("item_index", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("launch_state", sa.String(length=40), nullable=False, server_default="launched")
        )
        batch_op.add_column(sa.Column("launch_error", JSONType(), nullable=True))
        batch_op.create_unique_constraint(
            "uq_delegation_evidence_slots_cohort_item_index",
            ["cohort_id", "item_index"],
        )
        batch_op.create_check_constraint(
            "ck_delegation_evidence_slots_launch_state",
            "launch_state IN ('planned', 'launched', 'launch_failed')",
        )
        batch_op.create_index(
            "ix_delegation_evidence_slots_launch_state",
            ["launch_state"],
        )


def downgrade() -> None:
    # The previous schema cannot represent manual batch slots without tickets.
    # Downgrading therefore intentionally removes native manual batches (and
    # their slots) before restoring the legacy ticket_id NOT NULL contract.
    # Delete slots explicitly instead of depending on database-specific FK
    # cascade enforcement during an Alembic downgrade.
    cohorts = sa.table(
        "delegation_evidence_cohorts",
        sa.column("cohort_id", UUIDType()),
        sa.column("completion_owner", sa.String(length=40)),
    )
    slots = sa.table(
        "delegation_evidence_slots",
        sa.column("cohort_id", UUIDType()),
    )
    manual_batch_ids = sa.select(cohorts.c.cohort_id).where(
        cohorts.c.completion_owner == "manual_collection"
    )
    op.execute(sa.delete(slots).where(slots.c.cohort_id.in_(manual_batch_ids)))
    op.execute(sa.delete(cohorts).where(cohorts.c.completion_owner == "manual_collection"))

    with op.batch_alter_table("delegation_evidence_slots") as batch_op:
        batch_op.drop_index("ix_delegation_evidence_slots_launch_state")
        batch_op.drop_constraint("ck_delegation_evidence_slots_launch_state", type_="check")
        batch_op.drop_constraint("uq_delegation_evidence_slots_cohort_item_index", type_="unique")
        batch_op.drop_column("launch_error")
        batch_op.drop_column("launch_state")
        batch_op.drop_column("item_index")
        batch_op.alter_column("ticket_id", existing_type=UUIDType(), nullable=False)

    with op.batch_alter_table("delegation_evidence_cohorts") as batch_op:
        batch_op.drop_index("ix_delegation_evidence_cohorts_collection_status")
        batch_op.drop_constraint(
            "ck_delegation_evidence_cohorts_collection_status",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_delegation_evidence_cohorts_completion_owner",
            type_="check",
        )
        batch_op.drop_column("collected_at")
        batch_op.drop_column("collection_status")
        batch_op.drop_column("completion_owner")
