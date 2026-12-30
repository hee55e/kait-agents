"""merge social auth + ai instance token heads

Revision ID: 20260214_merge_auth_social_ai_instance_heads
Revises: 20260214_add_ai_instance_tokens, 20260214_add_social_auth_tables
Create Date: 2026-02-14
"""

from __future__ import annotations

# revision identifiers, used by Alembic.
revision = "20260214_merge_auth_social_ai_instance_heads"
down_revision = ("20260214_add_ai_instance_tokens", "20260214_add_social_auth_tables")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # merge-only revision: schema change 없음
    pass


def downgrade() -> None:
    # merge-only revision: schema change 없음
    pass

