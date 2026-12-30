"""Add the durable encrypted Owner login credential vault.

No expiry column on purpose: a saved sign-in is not a live transaction, so nothing here
is bound to an execution, a lease or a process generation.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "20261130_login_credentials"
down_revision = "20261129_projects_members"
branch_labels = None
depends_on = None


def upgrade():
    uid = sa.CHAR(36).with_variant(UUID(as_uuid=True), "postgresql")
    op.create_table(
        "login_credentials",
        sa.Column("credential_id", uid, primary_key=True),
        sa.Column("user_id", uid, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("origin", sa.String(270), nullable=False),
        sa.Column("label", sa.String(255), nullable=False, server_default=""),
        sa.Column("identifier_encrypted", sa.Text(), nullable=False),
        sa.Column("password_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "origin", name="uq_login_credentials_user_origin"),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_login_credentials_status"),
    )
    op.create_index("ix_login_credentials_user_status", "login_credentials", ["user_id", "status"])


def downgrade():
    op.drop_index("ix_login_credentials_user_status", table_name="login_credentials")
    op.drop_table("login_credentials")
