"""add append-only error ledger acknowledgements

Revision ID: 20260729_add_error_ledger_acks
Revises: 20260721_harden_delegation_queue_ordering
Create Date: 2026-07-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260729_add_error_ledger_acks"
down_revision = "20260721_harden_delegation_queue_ordering"
branch_labels = None
depends_on = None


_UUID = sa.CHAR(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")

_ACTIVE_ACK = sa.text("superseded_at IS NULL")


def upgrade() -> None:
    op.create_table(
        "error_ledger_acks",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("fingerprint", sa.String(length=12), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_by", sa.String(length=255), nullable=False),
        sa.Column(
            "ack_note",
            sa.Text(),
            nullable=False,
            comment="Required. What was actually tried.",
        ),
        sa.Column("ack_action_taken", sa.String(length=120), nullable=True),
        sa.Column(
            "seen_through_last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="Group last_seen at ack time. Recurrence watermark.",
        ),
        sa.Column("seen_through_occurrence_count", sa.Integer(), nullable=False),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(trim(ack_note)) > 0",
            name="ck_error_ledger_acks_ack_note_not_blank",
        ),
        sa.CheckConstraint(
            "length(trim(acknowledged_by)) > 0",
            name="ck_error_ledger_acks_acknowledged_by_not_blank",
        ),
        sa.CheckConstraint(
            "seen_through_occurrence_count >= 0",
            name="ck_error_ledger_acks_occurrence_count_non_negative",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_error_ledger_acks_fingerprint",
        "error_ledger_acks",
        ["fingerprint"],
    )
    op.create_index(
        "ix_error_ledger_acks_fingerprint_acknowledged_at",
        "error_ledger_acks",
        ["fingerprint", "acknowledged_at"],
    )
    # Append-only invariant: superseded rows keep their content, so uniqueness
    # only applies to the single active ack per fingerprint.
    op.create_index(
        "uq_error_ledger_acks_active_fingerprint",
        "error_ledger_acks",
        ["fingerprint"],
        unique=True,
        postgresql_where=_ACTIVE_ACK,
        sqlite_where=_ACTIVE_ACK,
    )


def downgrade() -> None:
    op.drop_index("uq_error_ledger_acks_active_fingerprint", table_name="error_ledger_acks")
    op.drop_index("ix_error_ledger_acks_fingerprint_acknowledged_at", table_name="error_ledger_acks")
    op.drop_index("ix_error_ledger_acks_fingerprint", table_name="error_ledger_acks")
    op.drop_table("error_ledger_acks")
