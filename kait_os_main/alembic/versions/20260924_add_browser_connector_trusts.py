"""add browser connector pairing trusts (approve once, reconnect automatically)

Revision ID: 20260924_browser_connector_trusts
Revises: 20260920_local_mcp_approval
Create Date: 2026-09-24

Adds one table and nothing else. Owner: services/browser/connector_trust.py.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20260924_browser_connector_trusts"
down_revision = "20260920_local_mcp_approval"
branch_labels = None
depends_on = None

TABLE = "browser_connector_trusts"


def _uuid_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(36)


def _json_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("trust_id", sa.String(32), primary_key=True),
        sa.Column("user_id", _uuid_type(bind), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("install_id", sa.String(32), nullable=False),
        sa.Column("extension_id", sa.String(32), nullable=False),
        sa.Column("browser_family", sa.String(32), nullable=False),
        sa.Column("profile_directory", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("key_encrypted", sa.Text(), nullable=False),
        sa.Column("key_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_auth_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(16), nullable=True),
        sa.Column("revoke_delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("extension_version", sa.String(64), nullable=False, server_default=""),
        sa.Column("browser_product", sa.String(128), nullable=False, server_default=""),
        sa.Column("metadata", _json_type(bind), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'active', 'revoked')", name="ck_browser_connector_trust_status"),
        sa.CheckConstraint(
            "revoked_by IS NULL OR revoked_by IN ('studio', 'browser', 'system')",
            name="ck_browser_connector_trust_revoked_by",
        ),
    )
    op.create_index("ix_browser_connector_trusts_install_user", TABLE, ["install_id", "user_id"])


def downgrade() -> None:
    op.drop_index("ix_browser_connector_trusts_install_user", table_name=TABLE)
    op.drop_table(TABLE)
