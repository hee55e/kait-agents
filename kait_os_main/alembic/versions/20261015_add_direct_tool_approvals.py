"""Add durable direct-tool approval requests.

Revision ID: 20261015_direct_tool_approvals
Revises: 20260925_delegation_session_lineages
Create Date: 2026-10-15
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261015_direct_tool_approvals"
down_revision = "20260925_delegation_session_lineages"
branch_labels = None
depends_on = None

TABLE = "direct_tool_approvals"


def _uuid_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.CHAR(36)


def _json_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    bind = op.get_bind()
    uuid_type = _uuid_type(bind)
    json_type = _json_type(bind)

    op.create_table(
        TABLE,
        sa.Column("request_id", uuid_type, nullable=False),
        sa.Column("user_id", _uuid_type(bind), nullable=False),
        sa.Column("retry_key", sa.String(length=160), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=80), nullable=False),
        sa.Column("profile_name", sa.String(length=40), nullable=False),
        sa.Column("raw_args", json_type, nullable=False),
        sa.Column("prepared_args", _json_type(bind), nullable=False),
        sa.Column("prepared_fingerprint", sa.String(length=200), nullable=False),
        sa.Column("schema_digest", sa.String(length=64), nullable=False),
        sa.Column("policy_snapshot", _json_type(bind), nullable=False),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("risk_level", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=True),
        sa.Column("claim_id", _uuid_type(bind), nullable=True),
        sa.Column("response", _json_type(bind), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("decided_at", sa.BigInteger(), nullable=True),
        sa.Column("claimed_at", sa.BigInteger(), nullable=True),
        sa.Column("completed_at", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("request_id"),
        sa.UniqueConstraint("user_id", "retry_key", name="uq_direct_tool_approval_owner_retry"),
        sa.CheckConstraint("version > 0", name="ck_direct_tool_approval_version"),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected','cancelled','expired','dispatching','completed','failed','held')",
            name="ck_direct_tool_approval_status",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_direct_tool_approval_expiry"),
    )
    op.create_index(
        "ix_direct_tool_approval_owner_created", TABLE, ["user_id", "created_at"]
    )
    op.create_index(
        "ix_direct_tool_approval_status_expiry", TABLE, ["status", "expires_at"]
    )
    op.create_index(
        "ix_direct_tool_approval_status_completed", TABLE, ["status", "completed_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_direct_tool_approval_status_completed", table_name=TABLE)
    op.drop_index("ix_direct_tool_approval_status_expiry", table_name=TABLE)
    op.drop_index("ix_direct_tool_approval_owner_created", table_name=TABLE)
    op.drop_table(TABLE)
