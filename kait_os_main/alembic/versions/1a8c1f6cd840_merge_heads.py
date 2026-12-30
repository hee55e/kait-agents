"""Merge heads

Revision ID: 1a8c1f6cd840
Revises: add_world_session, revert_to_streaming_enabled
Create Date: 2025-09-12 22:55:31.058907

"""

# revision identifiers, used by Alembic.
revision = "1a8c1f6cd840"
down_revision = ("add_world_session", "revert_to_streaming_enabled")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
