"""Store the account's saved profile images separately from its primary avatar."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "20261121_user_profile_gallery"
down_revision = "20261102_ai_portfolio"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy accounts project their scalar avatar into a one-image gallery on read.
    op.add_column(
        "users",
        sa.Column("profile_image_urls", sa.JSON().with_variant(ARRAY(sa.Text()), "postgresql"), nullable=True),
    )


def downgrade():
    op.drop_column("users", "profile_image_urls")
