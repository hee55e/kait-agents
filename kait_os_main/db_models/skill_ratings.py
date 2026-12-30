"""Account-scoped like/dislike ratings for Skill names.

One row per ``(account, Skill name, rater)``. A rater is either the account
owner (``owner_user``) or one executing AI instance (``ai``). A rating is
evaluation evidence only: it never grants, binds, activates, trashes or invokes
a Skill, and it never changes admission state.

Counts are accumulated per account from every rater row, so the owner's own
vote and each AI's vote add up instead of overwriting one another.
"""

from __future__ import annotations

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

RATING_VERDICT_LIKE = "like"
RATING_VERDICT_DISLIKE = "dislike"

RATER_KIND_OWNER = "owner_user"
RATER_KIND_AI = "ai"


class SkillRating(Base):
    """One rater's current verdict on one Skill name."""

    __tablename__ = "skill_ratings"

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    name = Column(String(120), primary_key=True)
    rater_kind = Column(String(16), primary_key=True)
    # Empty string for the account owner; the AI instance id for an AI rater.
    # Part of the key so several raters accumulate instead of replacing.
    rater_id = Column(String(64), primary_key=True, default="")

    verdict = Column(String(8), nullable=False)
    # Revision the rater was looking at, when the caller supplied one.
    revision = Column(String(64), nullable=True)
    # Untrusted caller text. Stored as data, never replayed as an instruction.
    note = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now, onupdate=get_utc_now)

    __table_args__ = (
        CheckConstraint("verdict IN ('like','dislike')", name="ck_skill_ratings_verdict"),
        CheckConstraint("rater_kind IN ('owner_user','ai')", name="ck_skill_ratings_rater_kind"),
        Index("idx_skill_ratings_owner_name", "user_id", "name"),
    )
