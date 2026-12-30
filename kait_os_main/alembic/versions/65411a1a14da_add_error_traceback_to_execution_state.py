"""add_error_traceback_to_execution_state

Revision ID: 65411a1a14da
Revises: 20251202_execution_states
Create Date: 2025-12-03 01:14:17.531686

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "65411a1a14da"
down_revision = "20251202_execution_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add error_traceback column to execution_states table."""
    op.add_column(
        "execution_states",
        sa.Column("error_traceback", sa.String(), nullable=True, comment="에러 발생 시 전체 스택트레이스"),
    )


def downgrade() -> None:
    """Remove error_traceback column from execution_states table."""
    op.drop_column("execution_states", "error_traceback")
