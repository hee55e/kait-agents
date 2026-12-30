"""add execution_event_journal append-only ledger

Revision ID: 20260312_add_execution_event_journal
Revises: 20260221_normalize_intelligence_taxonomy_categories
Create Date: 2026-03-12
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260312_add_execution_event_journal"
down_revision = "20260221_normalize_intelligence_taxonomy_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_event_journal",
        sa.Column("journal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("turn_id", sa.String(length=64), nullable=True),
        sa.Column("stream_id", sa.String(length=255), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("source", sa.String(length=80), nullable=False, server_default="execution_runtime"),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("journal_id"),
        sa.UniqueConstraint("execution_id", "seq", name="uq_execution_event_journal_execution_seq"),
        sa.UniqueConstraint(
            "execution_id",
            "idempotency_key",
            name="uq_execution_event_journal_execution_idempotency",
        ),
    )

    op.create_index(
        "ix_execution_event_journal_execution_created",
        "execution_event_journal",
        ["execution_id", "created_at"],
    )
    op.create_index(
        "ix_execution_event_journal_session_created",
        "execution_event_journal",
        ["session_id", "created_at"],
    )
    op.create_index(
        "ix_execution_event_journal_execution_event_type_created",
        "execution_event_journal",
        ["execution_id", "event_type", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("execution_event_journal")
