"""Account-scoped presentation icons for Skill names.

One row per ``(account, Skill name)``. An icon is presentation metadata only:
it never grants, binds, activates, trashes or invokes a Skill, and it never
enters the runtime Skill manifest or its request-snapshot fingerprint.

Keying by name (not by a ``UserSkill`` row id) lets the account put an icon on
any visible Skill, including file-backed packages that have no DB row.
"""

from __future__ import annotations

from sqlalchemy import Column, DateTime, ForeignKey, String, Text

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now


class SkillIcon(Base):
    """One account's presentation icon for one Skill name."""

    __tablename__ = "skill_icons"

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    name = Column(String(120), primary_key=True)
    # Validated through the shared profile-image validator on write and
    # re-sanitized on read: http(s) URL, hostless /api/v1/assets/images/... path,
    # or a base64 data:image URL. Never HTML.
    icon_url = Column(Text, nullable=False)

    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now, onupdate=get_utc_now)
