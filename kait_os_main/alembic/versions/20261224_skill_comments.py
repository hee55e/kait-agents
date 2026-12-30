"""add skill_comments and skill_comment_reactions for the Skill community board

One row per comment/reply in ``skill_comments`` and one row per rater reaction
in ``skill_comment_reactions``. Both are account-scoped community evidence
only: they never enter the runtime Skill manifest or any admission/binding
decision. Keying by Skill name lets the account comment on any visible Skill,
including file-backed packages that have no ``user_skills`` row.

Revision ID: 20261224_skill_comments
Revises: 20261224_skill_icons
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261224_skill_comments"
down_revision = "20261224_skill_icons"
branch_labels = None
depends_on = None


def _uuid_column() -> sa.types.TypeEngine:
    """Native UUID on PostgreSQL, CHAR(36) elsewhere (SQLite test databases)."""
    return sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")


def upgrade() -> None:
    uid = _uuid_column()

    op.create_table(
        "skill_comments",
        sa.Column("comment_id", uid, nullable=False),
        sa.Column("user_id", uid, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("parent_id", uid, nullable=True),
        sa.Column("author_kind", sa.String(length=16), nullable=False),
        sa.Column("author_id", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("author_name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("author_avatar_url", sa.Text(), nullable=True),
        sa.Column("processor_id", sa.String(length=64), nullable=True),
        sa.Column("processor_name", sa.String(length=200), nullable=True),
        sa.Column("model_name", sa.String(length=200), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(length=8), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="comment"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("comment_id", name="pk_skill_comments"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], ondelete="CASCADE", name="fk_skill_comments_user_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["skill_comments.comment_id"], ondelete="CASCADE",
            name="fk_skill_comments_parent_id_skill_comments",
        ),
        sa.CheckConstraint("author_kind IN ('owner_user','ai')", name="ck_skill_comments_author_kind"),
        sa.CheckConstraint("source IN ('comment','rating')", name="ck_skill_comments_source"),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('like','dislike')", name="ck_skill_comments_verdict",
        ),
    )
    op.create_index("idx_skill_comments_owner_name", "skill_comments", ["user_id", "name", "created_at"])
    op.create_index("idx_skill_comments_parent", "skill_comments", ["parent_id"])

    op.create_table(
        "skill_comment_reactions",
        sa.Column("comment_id", uid, nullable=False),
        sa.Column("rater_kind", sa.String(length=16), nullable=False),
        sa.Column("rater_id", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("reaction", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("comment_id", "rater_kind", "rater_id", "reaction", name="pk_skill_comment_reactions"),
        sa.ForeignKeyConstraint(
            ["comment_id"], ["skill_comments.comment_id"], ondelete="CASCADE",
            name="fk_skill_comment_reactions_comment_id_skill_comments",
        ),
        sa.CheckConstraint(
            "rater_kind IN ('owner_user','ai')", name="ck_skill_comment_reactions_rater_kind",
        ),
    )
    op.create_index("idx_skill_comment_reactions_comment", "skill_comment_reactions", ["comment_id"])


def downgrade() -> None:
    op.drop_index("idx_skill_comment_reactions_comment", table_name="skill_comment_reactions")
    op.drop_table("skill_comment_reactions")
    op.drop_index("idx_skill_comments_parent", table_name="skill_comments")
    op.drop_index("idx_skill_comments_owner_name", table_name="skill_comments")
    op.drop_table("skill_comments")
