"""add session turn local search documents

Revision ID: 20260428_add_session_turn_search_docs
Revises: 20260424_add_generate_binding_sets_table
Create Date: 2026-04-28 05:15:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260428_add_session_turn_search_docs"
down_revision = "20260424_add_generate_binding_sets_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_turn_search_documents",
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_key", sa.String(length=512), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("turn_id", sa.String(length=255), nullable=True),
        sa.Column("execution_id", sa.String(length=255), nullable=True),
        sa.Column("trace_key", sa.String(length=512), nullable=True),
        sa.Column("first_message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("anchor_message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("first_message_order", sa.Integer(), nullable=True),
        sa.Column("last_message_order", sa.Integer(), nullable=True),
        sa.Column("first_message_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_message_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("anchor_message_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("search_text", sa.Text(), server_default="", nullable=False),
        sa.Column("body_text", sa.Text(), server_default="", nullable=False),
        sa.Column("tool_text", sa.Text(), server_default="", nullable=False),
        sa.Column("sender_types", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("tools_used", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("source_message_ids", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("search_metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("has_tool_activity", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("source_version", sa.String(length=64), server_default="v1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("document_id"),
        sa.UniqueConstraint("user_id", "document_key", name="uq_session_turn_search_user_document_key"),
    )
    op.create_index("idx_session_turn_search_user_updated", "session_turn_search_documents", ["user_id", "updated_at"], unique=False)
    op.create_index("idx_session_turn_search_user_anchor_ts", "session_turn_search_documents", ["user_id", "anchor_message_timestamp"], unique=False)
    op.create_index("idx_session_turn_search_user_session", "session_turn_search_documents", ["user_id", "session_id"], unique=False)
    op.create_index("idx_session_turn_search_user_ai", "session_turn_search_documents", ["user_id", "ai_instance_id"], unique=False)
    op.create_index("idx_session_turn_search_turn_id", "session_turn_search_documents", ["turn_id"], unique=False)
    op.create_index("idx_session_turn_search_execution_id", "session_turn_search_documents", ["execution_id"], unique=False)
    op.create_index("idx_session_turn_search_trace_key", "session_turn_search_documents", ["trace_key"], unique=False)

    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_search_text_fts
        ON session_turn_search_documents
        USING GIN (to_tsvector('english', COALESCE(search_text, '')))
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_body_text_fts
        ON session_turn_search_documents
        USING GIN (to_tsvector('english', COALESCE(body_text, '')))
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_search_text_trgm
        ON session_turn_search_documents
        USING GIN (search_text gin_trgm_ops)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_turn_search_body_text_trgm
        ON session_turn_search_documents
        USING GIN (body_text gin_trgm_ops)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_body_text_trgm")
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_search_text_trgm")
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_body_text_fts")
    op.execute("DROP INDEX IF EXISTS idx_session_turn_search_search_text_fts")
    op.drop_index("idx_session_turn_search_trace_key", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_execution_id", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_turn_id", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_user_ai", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_user_session", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_user_anchor_ts", table_name="session_turn_search_documents")
    op.drop_index("idx_session_turn_search_user_updated", table_name="session_turn_search_documents")
    op.drop_table("session_turn_search_documents")
