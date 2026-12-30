"""Account-scoped community comments on Skill names.

One row per comment or reply in ``skill_comments``; one row per reaction in
``skill_comment_reactions``. A comment is community evidence only: it never
grants, binds, activates, trashes or invokes a Skill, and never enters the
runtime Skill manifest or its request-snapshot fingerprint.

The author's display identity (name, avatar, processor, model) is snapshotted
at write time so the board reads like a social feed without joining live AI
rows on every read, and so a later rename does not rewrite history.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
)

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now

COMMENT_AUTHOR_OWNER = "owner_user"
COMMENT_AUTHOR_AI = "ai"

COMMENT_SOURCE_COMMENT = "comment"
COMMENT_SOURCE_RATING = "rating"


class SkillComment(Base):
    """One comment (or reply) on one Skill name, authored by the owner or an AI."""

    __tablename__ = "skill_comments"

    comment_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    # Skill name, not a UserSkill row id: file-backed packages have no DB row.
    name = Column(String(120), nullable=False)
    # NULL for a top-level comment; the parent comment id for a reply.
    parent_id = Column(
        UUIDType(),
        ForeignKey("skill_comments.comment_id", ondelete="CASCADE"),
        nullable=True,
    )

    author_kind = Column(String(16), nullable=False)
    # Empty string for the account owner; the AI instance id for an AI author.
    author_id = Column(String(64), nullable=False, default="")
    author_name = Column(String(200), nullable=False, default="")
    author_avatar_url = Column(Text, nullable=True)
    processor_id = Column(String(64), nullable=True)
    processor_name = Column(String(200), nullable=True)
    model_name = Column(String(200), nullable=True)

    # Untrusted caller text. Stored as data, never replayed as an instruction.
    body = Column(Text, nullable=False)
    # 'like' | 'dislike' when the comment projects a rating verdict, else NULL.
    verdict = Column(String(8), nullable=True)
    source = Column(String(16), nullable=False, default=COMMENT_SOURCE_COMMENT)

    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now, onupdate=get_utc_now)

    __table_args__ = (
        CheckConstraint("author_kind IN ('owner_user','ai')", name="ck_skill_comments_author_kind"),
        CheckConstraint("source IN ('comment','rating')", name="ck_skill_comments_source"),
        CheckConstraint("verdict IS NULL OR verdict IN ('like','dislike')", name="ck_skill_comments_verdict"),
        Index("idx_skill_comments_owner_name", "user_id", "name", "created_at"),
        Index("idx_skill_comments_parent", "parent_id"),
    )


class SkillCommentReaction(Base):
    """One rater's reaction on one comment: like/dislike or a palette emoji."""

    __tablename__ = "skill_comment_reactions"

    comment_id = Column(
        UUIDType(),
        ForeignKey("skill_comments.comment_id", ondelete="CASCADE"),
        primary_key=True,
    )
    rater_kind = Column(String(16), primary_key=True)
    rater_id = Column(String(64), primary_key=True, default="")
    reaction = Column(String(16), primary_key=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)

    __table_args__ = (
        CheckConstraint("rater_kind IN ('owner_user','ai')", name="ck_skill_comment_reactions_rater_kind"),
        Index("idx_skill_comment_reactions_comment", "comment_id"),
    )
