"""add corpus local search documents

Revision ID: 20260505_add_corpus_search_documents
Revises: 20260504_add_session_turn_search_tsvector
Create Date: 2026-05-05 07:45:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260505_add_corpus_search_documents"
down_revision = "20260504_add_session_turn_search_tsvector"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "corpus_search_documents",
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_key", sa.String(length=512), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("processor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("imprint_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("path", sa.String(length=2048), nullable=False),
        sa.Column("folder", sa.String(length=2048), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("imprint_type", sa.String(length=80), nullable=False),
        sa.Column("node_type", sa.String(length=80), nullable=False),
        sa.Column("is_on", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("context_projection", sa.String(length=20), server_default=sa.text("'index'"), nullable=False),
        sa.Column("is_dir", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("search_text", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("content_text", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("metadata_text", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("heading_text", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("search_metadata", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("source_version", sa.String(length=64), server_default=sa.text("'v1'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("document_id"),
        sa.UniqueConstraint("user_id", "processor_id", "imprint_id", name="uq_corpus_search_user_processor_imprint"),
        sa.UniqueConstraint("user_id", "processor_id", "document_key", name="uq_corpus_search_user_processor_document_key"),
    )
    op.create_index("idx_corpus_search_user_processor", "corpus_search_documents", ["user_id", "processor_id"], unique=False)
    op.create_index(
        "idx_corpus_search_user_processor_on", "corpus_search_documents", ["user_id", "processor_id", "is_on"], unique=False
    )
    op.create_index(
        "idx_corpus_search_user_processor_context_projection",
        "corpus_search_documents",
        ["user_id", "processor_id", "context_projection"],
        unique=False,
    )
    op.create_index(
        "idx_corpus_search_user_processor_kind", "corpus_search_documents", ["user_id", "processor_id", "kind"], unique=False
    )
    op.create_index(
        "idx_corpus_search_user_processor_folder", "corpus_search_documents", ["user_id", "processor_id", "folder"], unique=False
    )
    op.create_index(
        "idx_corpus_search_user_processor_path", "corpus_search_documents", ["user_id", "processor_id", "path"], unique=False
    )
    op.create_index("idx_corpus_search_imprint_id", "corpus_search_documents", ["imprint_id"], unique=False)

    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        """
        ALTER TABLE corpus_search_documents
        ADD COLUMN IF NOT EXISTS search_tsvector tsvector
        GENERATED ALWAYS AS (to_tsvector('english'::regconfig, COALESCE(search_text, ''))) STORED
        """
    )
    op.execute(
        """
        ALTER TABLE corpus_search_documents
        ADD COLUMN IF NOT EXISTS content_tsvector tsvector
        GENERATED ALWAYS AS (to_tsvector('english'::regconfig, COALESCE(content_text, ''))) STORED
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_search_tsvector_gin
        ON corpus_search_documents
        USING GIN (search_tsvector)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_content_tsvector_gin
        ON corpus_search_documents
        USING GIN (content_tsvector)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_path_trgm
        ON corpus_search_documents
        USING GIN (path gin_trgm_ops)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_name_trgm
        ON corpus_search_documents
        USING GIN (name gin_trgm_ops)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_corpus_search_search_text_trgm
        ON corpus_search_documents
        USING GIN (search_text gin_trgm_ops)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_search_text_trgm")
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_name_trgm")
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_path_trgm")
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_content_tsvector_gin")
    op.execute("DROP INDEX IF EXISTS idx_corpus_search_search_tsvector_gin")
    op.execute("ALTER TABLE corpus_search_documents DROP COLUMN IF EXISTS content_tsvector")
    op.execute("ALTER TABLE corpus_search_documents DROP COLUMN IF EXISTS search_tsvector")
    op.drop_index("idx_corpus_search_imprint_id", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor_path", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor_folder", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor_kind", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor_context_projection", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor_on", table_name="corpus_search_documents")
    op.drop_index("idx_corpus_search_user_processor", table_name="corpus_search_documents")
    op.drop_table("corpus_search_documents")
