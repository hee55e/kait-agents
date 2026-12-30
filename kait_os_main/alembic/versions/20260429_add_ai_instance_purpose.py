"""add ai instance purpose

Revision ID: 20260429_add_ai_instance_purpose
Revises: 20260428_add_session_turn_search_docs
Create Date: 2026-04-29 08:05:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260429_add_ai_instance_purpose"
down_revision = "20260428_add_session_turn_search_docs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_instances", sa.Column("purpose", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_instances", "purpose")
