"""repair corpus revision event mutation fields

Revision ID: 20260501_repair_corpus_revision_event_mutation_fields
Revises: 20260429_add_corpus_revision_events
Create Date: 2026-05-01 18:00:00
"""

from __future__ import annotations

from alembic import op


revision = "20260501_repair_corpus_revision_event_mutation_fields"
down_revision = "20260429_add_corpus_revision_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Repair live/stale ledgers whose original revision was applied before the
    current mutation-field contract was finalized.

    The preceding 20260429 revision is now the canonical create-table contract
    and already includes these fields for fresh databases. Therefore this repair
    migration must be idempotent: on fresh DBs it is a no-op; on stale live DBs it
    adds only the missing nullable fields required by current write paths.
    """

    op.execute("ALTER TABLE corpus_revision_events ADD COLUMN IF NOT EXISTS changed_fields JSONB")
    op.execute("ALTER TABLE corpus_revision_events ADD COLUMN IF NOT EXISTS change_reason TEXT")


def downgrade() -> None:
    """No-op by design.

    These columns are part of the current canonical 20260429 base migration. A
    downgrade from this repair migration must not drop canonical columns on fresh
    databases where they were created by the base revision itself.
    """

    return None
