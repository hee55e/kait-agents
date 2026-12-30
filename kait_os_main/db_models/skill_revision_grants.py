"""Explicit account consent for one reviewed artifact, not a tool grant."""
from sqlalchemy import Column, DateTime, ForeignKey, String

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now


class SkillRevisionGrant(Base):
    __tablename__ = "skill_revision_grants"

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    revision = Column(String(64), primary_key=True)
    source_id = Column(String(64), primary_key=True)
    granted_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
