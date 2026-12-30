"""Add the AI-wide trigger gate without rewriting any trigger definitions."""

import sqlalchemy as sa

from alembic import op

revision = "20261217_ai_trigger_gate"
down_revision = "20261216_skill_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_instances", sa.Column("triggers_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("ai_instances", sa.Column("trigger_gate_changed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_instances", "trigger_gate_changed_at")
    op.drop_column("ai_instances", "triggers_enabled")
