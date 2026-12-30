"""add corpus context projection policy

Revision ID: 20260506_add_corpus_context_projection
Revises: 20260505_add_corpus_search_documents
Create Date: 2026-05-06 10:45:00
"""

from __future__ import annotations

from alembic import op


revision = "20260506_add_corpus_context_projection"
down_revision = "20260505_add_corpus_search_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Introduce explicit 3-state corpus default-context projection.

    Legacy ``is_on`` remains a compatibility projection:
    - is_on=true  -> context_projection='content'
    - is_on=false -> context_projection='index'

    ``none`` is intentionally only created by explicit future writes/updates;
    this migration must not turn legacy inactive corpus into hidden/archive.
    """

    op.execute(
        """
        ALTER TABLE neural_imprints
        ADD COLUMN IF NOT EXISTS context_projection VARCHAR(20) NOT NULL DEFAULT 'index'
        """
    )
    op.execute(
        """
        UPDATE neural_imprints
        SET context_projection = CASE WHEN is_on THEN 'content' ELSE 'index' END
        WHERE context_projection IS NULL OR context_projection NOT IN ('content', 'index', 'none')
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_neural_imprints_user_processor_context_projection
        ON neural_imprints (user_id, processor_id, context_projection)
        """
    )

    op.execute(
        """
        ALTER TABLE corpus_search_documents
        ADD COLUMN IF NOT EXISTS context_projection VARCHAR(20) NOT NULL DEFAULT 'index'
        """
    )
    op.execute(
        """
        UPDATE corpus_search_documents
        SET context_projection = CASE WHEN is_on THEN 'content' ELSE 'index' END
        WHERE context_projection IS NULL OR context_projection NOT IN ('content', 'index', 'none')
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_user_processor_context_projection
        ON corpus_search_documents (user_id, processor_id, context_projection)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_user_processor_context_projection")
    op.execute("ALTER TABLE corpus_search_documents DROP COLUMN IF EXISTS context_projection")
    op.execute("DROP INDEX IF EXISTS ix_neural_imprints_user_processor_context_projection")
    op.execute("ALTER TABLE neural_imprints DROP COLUMN IF EXISTS context_projection")
