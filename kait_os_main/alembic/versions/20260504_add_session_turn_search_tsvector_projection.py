"""add stored tsvector projection to session turn search documents

Revision ID: 20260504_add_session_turn_search_tsvector
Revises: 20260501_repair_corpus_revision_event_mutation_fields
Create Date: 2026-05-04 10:55:00
"""

from __future__ import annotations

from alembic import op


revision = "20260504_add_session_turn_search_tsvector"
down_revision = "20260501_repair_corpus_revision_event_mutation_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add projection-owned stored vectors for session search.

    The text columns remain the read-model payload and fuzzy-search source. These
    generated vectors are only the PostgreSQL FTS/rank projection so runtime
    search does not repeatedly execute to_tsvector over large text fields.
    """

    op.execute(
        """
        ALTER TABLE session_turn_search_documents
        ADD COLUMN IF NOT EXISTS search_tsvector tsvector
        GENERATED ALWAYS AS (to_tsvector('english'::regconfig, COALESCE(search_text, ''))) STORED
        """
    )
    op.execute(
        """
        ALTER TABLE session_turn_search_documents
        ADD COLUMN IF NOT EXISTS body_tsvector tsvector
        GENERATED ALWAYS AS (to_tsvector('english'::regconfig, COALESCE(body_text, ''))) STORED
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_search_tsvector_gin
        ON session_turn_search_documents
        USING GIN (search_tsvector)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_body_tsvector_gin
        ON session_turn_search_documents
        USING GIN (body_tsvector)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_body_tsvector_gin")
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_search_tsvector_gin")
    op.execute("ALTER TABLE session_turn_search_documents DROP COLUMN IF EXISTS body_tsvector")
    op.execute("ALTER TABLE session_turn_search_documents DROP COLUMN IF EXISTS search_tsvector")
