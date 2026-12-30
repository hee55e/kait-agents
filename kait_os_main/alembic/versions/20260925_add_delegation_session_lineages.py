"""add delegation session lineages (ai_network depth, cycle and concurrency admission)

Revision ID: 20260925_delegation_session_lineages
Revises: 20260924_browser_connector_trusts
Create Date: 2026-09-25

Adds one table and nothing else. Owner: services/execution/delegation_admission.py.
No backfill: a worker session created before this revision has no row and is
treated as a tree root until its next delegated ticket records one.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20260925_delegation_session_lineages"
down_revision = "20260924_browser_connector_trusts"
branch_labels = None
depends_on = None

TABLE = "delegation_session_lineages"
INDEX = "ix_delegation_session_lineages_user_root"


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
    if sa.inspect(bind).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("session_id", _uuid_type(bind), nullable=False),
        sa.Column("user_id", _uuid_type(bind), nullable=False),
        sa.Column("root_scope_id", _uuid_type(bind), nullable=False),
        sa.Column("root_scope_kind", sa.String(20), nullable=False),
        sa.Column("root_ai_instance_id", _uuid_type(bind), nullable=False),
        sa.Column("parent_session_id", _uuid_type(bind), nullable=True),
        sa.Column("parent_ai_instance_id", _uuid_type(bind), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("ancestor_ai_ids", _json_type(bind), nullable=False),
        sa.Column("max_delegation_depth", sa.Integer(), nullable=False),
        sa.Column("max_concurrent_delegations", sa.Integer(), nullable=False),
        sa.Column("last_ticket_id", _uuid_type(bind), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["last_ticket_id"], ["execution_states.execution_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("session_id"),
        sa.CheckConstraint("depth >= 1 AND depth <= 10", name="ck_delegation_session_lineages_depth"),
        sa.CheckConstraint(
            "max_delegation_depth >= 1 AND max_delegation_depth <= 10",
            name="ck_delegation_session_lineages_max_depth",
        ),
        sa.CheckConstraint(
            "max_concurrent_delegations >= 1 AND max_concurrent_delegations <= 100",
            name="ck_delegation_session_lineages_max_concurrent",
        ),
        sa.CheckConstraint(
            "root_scope_kind IN ('conversation', 'direct')",
            name="ck_delegation_session_lineages_root_scope_kind",
        ),
    )
    op.create_index(INDEX, TABLE, ["user_id", "root_scope_id"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
