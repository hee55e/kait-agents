"""add updated_at to chat_sessions

Revision ID: 20251114_add_updated_at
Revises: 20251113_fix_is_active
Create Date: 2025-11-14 17:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20251114_add_updated_at"
down_revision = "20251113_fix_is_active"
branch_labels = None
depends_on = None


def upgrade():
    # Add updated_at column with default value
    op.add_column(
        "chat_sessions", sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("now()"))
    )
    # Remove server default after backfilling (let application handle it)
    op.alter_column("chat_sessions", "updated_at", server_default=None)


def downgrade():
    op.drop_column("chat_sessions", "updated_at")
