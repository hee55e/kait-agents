"""Change cognitive_pipeline to JSONB for dynamic graphs

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2025-08-14 00:00:00

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "a1b2c3d4e5f6"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Convert ARRAY(UUID) -> JSONB with safe USING clause and default {}
    op.alter_column(
        "ai_instances",
        "cognitive_pipeline",
        existing_type=postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
        type_=postgresql.JSONB(astext_type=sa.Text()),
        postgresql_using="to_jsonb(cognitive_pipeline)",
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )


def downgrade() -> None:
    # Downgrade not supported safely due to potential graph JSON shape.
    # If only UUID arrays were stored in JSON, you can manually convert back.
    raise NotImplementedError("Downgrade to ARRAY(UUID) is not supported automatically.")
