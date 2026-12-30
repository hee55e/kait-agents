"""add_is_admin_field_and_fix_datetime

Revision ID: 7b2f49396f90
Revises: 20251114_add_user_env
Create Date: 2025-11-17 23:25:36.454058

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "7b2f49396f90"
down_revision = "20251114_add_user_env"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Add is_admin field to users table
    op.add_column("users", sa.Column("is_admin", sa.Boolean(), nullable=False, server_default="false"))

    # 2. Fix datetime columns in users table
    op.alter_column(
        "users",
        "created_at",
        type_=sa.DateTime(timezone=True),
        existing_type=sa.DateTime(),
        nullable=False,
        server_default=sa.text("now()"),
    )

    # 3. Fix datetime columns in chat_messages table
    op.alter_column(
        "chat_messages",
        "timestamp",
        type_=sa.DateTime(timezone=True),
        existing_type=sa.DateTime(),
        nullable=False,
        server_default=sa.text("now()"),
    )


def downgrade() -> None:
    # Revert datetime changes
    op.alter_column(
        "chat_messages", "timestamp", type_=sa.DateTime(), existing_type=sa.DateTime(timezone=True), nullable=False
    )

    op.alter_column(
        "users", "created_at", type_=sa.DateTime(), existing_type=sa.DateTime(timezone=True), nullable=False
    )

    # Remove is_admin column
    op.drop_column("users", "is_admin")
