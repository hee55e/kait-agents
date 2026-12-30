"""add slot_config column to user_tools

Revision ID: 20260131_tool_slot_config
Revises: 20251228_fk_cascade
Create Date: 2026-01-31
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260131_tool_slot_config"
down_revision = "20251228_fk_cascade"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """user_tools에 slot_config(JSONB) 컬럼 추가"""
    op.add_column("user_tools", sa.Column("slot_config", postgresql.JSONB, nullable=True))


def downgrade() -> None:
    """Rollback: slot_config 컬럼 제거"""
    op.drop_column("user_tools", "slot_config")
