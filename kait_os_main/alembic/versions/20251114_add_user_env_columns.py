"""add user env columns to executor config

Revision ID: 20251114_add_user_env
Revises: 20251114_add_updated_at
Create Date: 2025-11-14 22:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20251114_add_user_env"
down_revision = "20251114_add_updated_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add new columns for User Environment Variables
    op.add_column("user_executor_configs", sa.Column("encrypted_secrets", sa.Text(), nullable=True))

    op.add_column(
        "user_executor_configs",
        sa.Column(
            "env_variables",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.add_column(
        "user_executor_configs",
        sa.Column(
            "env_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    # Remove User Environment columns
    op.drop_column("user_executor_configs", "env_metadata")
    op.drop_column("user_executor_configs", "env_variables")
    op.drop_column("user_executor_configs", "encrypted_secrets")
