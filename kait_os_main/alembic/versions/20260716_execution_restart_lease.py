"""add execution restart continuity lease and recovery linkage

Revision ID: 20260716_execution_restart_lease
Revises: 20260714_add_corpus_edge_provenance
Create Date: 2026-07-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260716_execution_restart_lease"
down_revision = "20260714_add_corpus_edge_provenance"
branch_labels = None
depends_on = None


_RECOVERY_DISPOSITIONS = (
    "'claimed', 'verification_required', 'hold_unresolved_tool', "
    "'continuation_created'"
)


def upgrade() -> None:
    op.add_column(
        "execution_states",
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "execution_states",
        sa.Column("process_generation", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "execution_states",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "execution_states",
        sa.Column(
            "recovery_source_execution_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.add_column(
        "execution_states",
        sa.Column("recovery_disposition", sa.String(length=50), nullable=True),
    )

    op.create_foreign_key(
        "fk_execution_states_recovery_source_execution_id",
        "execution_states",
        "execution_states",
        ["recovery_source_execution_id"],
        ["execution_id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_execution_states_recovery_source_execution_id",
        "execution_states",
        ["recovery_source_execution_id"],
    )
    op.create_check_constraint(
        "ck_execution_states_lease_triplet_complete",
        "execution_states",
        "(lease_owner IS NULL AND process_generation IS NULL AND lease_expires_at IS NULL) "
        "OR (lease_owner IS NOT NULL AND process_generation IS NOT NULL AND lease_expires_at IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_execution_states_recovery_source_not_self",
        "execution_states",
        "recovery_source_execution_id IS NULL OR recovery_source_execution_id <> execution_id",
    )
    op.create_check_constraint(
        "ck_execution_states_recovery_disposition",
        "execution_states",
        f"recovery_disposition IS NULL OR recovery_disposition IN ({_RECOVERY_DISPOSITIONS})",
    )
    op.create_index(
        "ix_execution_states_restart_recovery_scan",
        "execution_states",
        ["status", "lease_expires_at", "process_generation"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_execution_states_restart_recovery_scan",
        table_name="execution_states",
    )
    op.drop_constraint(
        "ck_execution_states_recovery_disposition",
        "execution_states",
        type_="check",
    )
    op.drop_constraint(
        "ck_execution_states_recovery_source_not_self",
        "execution_states",
        type_="check",
    )
    op.drop_constraint(
        "ck_execution_states_lease_triplet_complete",
        "execution_states",
        type_="check",
    )
    op.drop_constraint(
        "uq_execution_states_recovery_source_execution_id",
        "execution_states",
        type_="unique",
    )
    op.drop_constraint(
        "fk_execution_states_recovery_source_execution_id",
        "execution_states",
        type_="foreignkey",
    )

    op.drop_column("execution_states", "recovery_disposition")
    op.drop_column("execution_states", "recovery_source_execution_id")
    op.drop_column("execution_states", "lease_expires_at")
    op.drop_column("execution_states", "process_generation")
    op.drop_column("execution_states", "lease_owner")
