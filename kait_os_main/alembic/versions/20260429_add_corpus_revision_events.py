"""add corpus revision events ledger

Revision ID: 20260429_add_corpus_revision_events
Revises: 20260429_add_ai_instance_purpose
Create Date: 2026-04-29 21:10:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260429_add_corpus_revision_events"
down_revision = "20260429_add_ai_instance_purpose"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "corpus_revision_events",
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("processor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("imprint_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("source_surface", sa.String(length=40), nullable=False, server_default="tool"),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_type", sa.String(length=40), nullable=False, server_default="user"),
        sa.Column("request_id", sa.String(length=255), nullable=True),
        sa.Column("correlation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("bulk_operation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("parent_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("before_version", sa.String(length=64), nullable=True),
        sa.Column("after_version", sa.String(length=64), nullable=True),
        sa.Column("before_content_hash", sa.String(length=64), nullable=True),
        sa.Column("after_content_hash", sa.String(length=64), nullable=True),
        sa.Column("version_alg", sa.String(length=40), nullable=False, server_default="sha256:c14n:v1"),
        sa.Column("unified_diff", sa.Text(), nullable=True),
        sa.Column("field_diff", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("changed_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("change_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_corpus_revision_events_user_processor_imprint_created",
        "corpus_revision_events",
        ["user_id", "processor_id", "imprint_id", "created_at"],
    )
    op.create_index(
        "ix_corpus_revision_events_processor_created",
        "corpus_revision_events",
        ["processor_id", "created_at"],
    )
    op.create_index("ix_corpus_revision_events_bulk_operation", "corpus_revision_events", ["bulk_operation_id"])
    op.create_index("ix_corpus_revision_events_request", "corpus_revision_events", ["request_id"])


def downgrade() -> None:
    op.drop_table("corpus_revision_events")
