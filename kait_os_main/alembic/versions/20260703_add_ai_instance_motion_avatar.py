"""add ai instance motion avatar

Revision ID: 20260703_add_ai_instance_motion_avatar
Revises: 20260626_add_corpus_revision_states
Create Date: 2026-07-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '20260703_add_ai_instance_motion_avatar'
down_revision = '20260626_add_corpus_revision_states'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'ai_instances',
        sa.Column(
            'motion_avatar',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True
        )
    )


def downgrade() -> None:
    op.drop_column('ai_instances', 'motion_avatar')
