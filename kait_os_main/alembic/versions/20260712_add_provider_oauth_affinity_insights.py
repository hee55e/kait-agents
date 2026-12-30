"""add provider OAuth affinity failover insights

Revision ID: 20260712_add_provider_oauth_affinity_insights
Revises: 20260712_add_provider_oauth_account_affinities
Create Date: 2026-07-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260712_add_provider_oauth_affinity_insights"
down_revision = "20260712_add_provider_oauth_account_affinities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_oauth_account_affinities",
        sa.Column(
            "last_selected_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column(
        "provider_oauth_account_affinities",
        sa.Column("previous_profile_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "provider_oauth_account_affinities",
        sa.Column("failover_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "provider_oauth_account_affinities",
        sa.Column("last_failover_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("provider_oauth_account_affinities", "last_failover_at")
    op.drop_column("provider_oauth_account_affinities", "failover_count")
    op.drop_column("provider_oauth_account_affinities", "previous_profile_id")

    op.drop_column("provider_oauth_account_affinities", "last_selected_at")