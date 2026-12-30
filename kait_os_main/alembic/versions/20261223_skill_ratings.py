"""add skill_ratings table for accumulated like/dislike verdicts

One row per ``(user_id, name, rater_kind, rater_id)``. The account owner and
each executing AI instance are separate raters, so their verdicts accumulate
instead of overwriting one another. A rating is evaluation evidence only: it
never grants, binds, activates, trashes or invokes a Skill.

Revision ID: 20261223_skill_ratings
Revises: 20261222_chat_messages_session_activity_index
Create Date: 2026-12-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_skill_ratings"
down_revision = "20261222_chat_messages_session_activity_index"
branch_labels = None
depends_on = None


def _uuid_column() -> sa.types.TypeEngine:
    """Native UUID on PostgreSQL, CHAR(36) elsewhere (SQLite test databases)."""
    return sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")


def upgrade() -> None:
    uid = _uuid_column()

    op.create_table(
        "skill_ratings",
        sa.Column("user_id", uid, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("rater_kind", sa.String(length=16), nullable=False),
        sa.Column("rater_id", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("verdict", sa.String(length=8), nullable=False),
        sa.Column("revision", sa.String(length=64), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("user_id", "name", "rater_kind", "rater_id", name="pk_skill_ratings"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="CASCADE",
            name="fk_skill_ratings_user_id_users",
        ),
        sa.CheckConstraint("verdict IN ('like','dislike')", name="ck_skill_ratings_verdict"),
        sa.CheckConstraint("rater_kind IN ('owner_user','ai')", name="ck_skill_ratings_rater_kind"),
    )
    op.create_index("idx_skill_ratings_owner_name", "skill_ratings", ["user_id", "name"])


def downgrade() -> None:
    op.drop_index("idx_skill_ratings_owner_name", table_name="skill_ratings")
    op.drop_table("skill_ratings")
