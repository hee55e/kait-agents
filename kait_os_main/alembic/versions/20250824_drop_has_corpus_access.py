"""Drop has_corpus_access column from processor_units

Revision ID: drop_has_corpus_access
Revises: add_user_executor_config
Create Date: 2025-08-24

This migration removes the obsolete has_corpus_access column from the processor_units table.
The corpus access is now determined by the presence of 'corpus' filter in the perception_pipeline,
making this column redundant and potentially confusing.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "remove_has_corpus_access"
down_revision = "add_user_executor_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the has_corpus_access column from processor_units table"""
    op.drop_column("processor_units", "has_corpus_access")


def downgrade() -> None:
    """Re-add the has_corpus_access column to processor_units table"""
    op.add_column(
        "processor_units", sa.Column("has_corpus_access", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )
