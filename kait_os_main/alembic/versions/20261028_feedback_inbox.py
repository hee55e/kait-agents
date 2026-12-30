"""Add shared feedback inbox and immutable activity history.
Revision ID: 20261028_feedback_inbox
Revises: 20261015_direct_tool_approvals
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261028_feedback_inbox"
down_revision = "20261015_direct_tool_approvals"
branch_labels = None
depends_on = None
U = sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
J = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "feedback_items",
        sa.Column("feedback_id", U, primary_key=True),
        sa.Column("user_id", U, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("area", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("priority", sa.String(20), nullable=False),
        sa.Column("details", J, nullable=False),
        sa.Column("actor", J, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(160)),
        sa.Column("duplicate_of", U, sa.ForeignKey("feedback_items.feedback_id", ondelete="SET NULL")),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('submitted','in_progress','deferred','completed','rejected')", name="ck_feedback_status"
        ),
        sa.CheckConstraint("kind IN ('bug','usability','efficiency','idea')", name="ck_feedback_kind"),
        sa.CheckConstraint("priority IN ('low','normal','high','critical')", name="ck_feedback_priority"),
        sa.CheckConstraint("version >= 1 AND occurrences >= 1", name="ck_feedback_counters"),
        sa.CheckConstraint(
            "duplicate_of IS NULL OR duplicate_of <> feedback_id", name="ck_feedback_not_self_duplicate"
        ),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_feedback_idempotency"),
    )
    op.create_index("ix_feedback_inbox", "feedback_items", ["user_id", "status", "updated_at"])
    op.create_index("ix_feedback_fingerprint", "feedback_items", ["user_id", "fingerprint"])
    op.create_table(
        "feedback_events",
        sa.Column("event_id", U, primary_key=True),
        sa.Column("feedback_id", U, sa.ForeignKey("feedback_items.feedback_id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(30), nullable=False),
        sa.Column("content", J, nullable=False),
        sa.Column("actor", J, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_feedback_event_history", "feedback_events", ["feedback_id", "created_at"])


def downgrade():
    op.drop_table("feedback_events")
    op.drop_table("feedback_items")
