"""add Processor-owned named config presets

Revision ID: 20260729_add_processor_config_presets
Revises: 20260729_add_error_ledger_acks
Create Date: 2026-07-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260729_add_processor_config_presets"
down_revision = "20260729_add_error_ledger_acks"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    dialect_name = op.get_bind().dialect.name
    empty_list_default = sa.text("'[]'::jsonb") if dialect_name == "postgresql" else sa.text("'[]'")
    op.add_column(
        "processor_units",
        sa.Column(
            "config_presets",
            _JSON,
            nullable=False,
            server_default=empty_list_default,
            comment="Processor-owned named config-only snapshots; runtime consumes canonical config instead.",
        ),
    )
    op.add_column(
        "processor_units",
        sa.Column(
            "active_config_preset_id",
            sa.String(length=36),
            nullable=True,
            comment="Advisory pointer to the preset matching canonical config.",
        ),
    )


def downgrade() -> None:
    op.drop_column("processor_units", "active_config_preset_id")
    op.drop_column("processor_units", "config_presets")
