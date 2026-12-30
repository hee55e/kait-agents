"""add token_ledger.entry_key for idempotent owner reconciliation

Revision ID: 20260415_add_token_ledger_entry_key
Revises: 20260415_drop_chat_messages_processor_pipeline
Create Date: 2026-04-15 12:10:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260415_add_token_ledger_entry_key"
down_revision = "20260415_drop_chat_messages_processor_pipeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("token_ledger", sa.Column("entry_key", sa.String(length=255), nullable=True))
    op.execute(
        """
        UPDATE token_ledger
        SET entry_key =
            session_id::text || ':' ||
            COALESCE(message_id::text, 'turn:' || COALESCE(turn_index::text, 'na')) || ':' ||
            COALESCE(iteration::text, '0')
        WHERE entry_key IS NULL
        """
    )
    op.alter_column("token_ledger", "entry_key", nullable=False)
    op.create_unique_constraint("uq_token_ledger_entry_key", "token_ledger", ["entry_key"])


def downgrade() -> None:
    op.drop_constraint("uq_token_ledger_entry_key", "token_ledger", type_="unique")
    op.drop_column("token_ledger", "entry_key")
