from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class ProviderOAuthProfile(Base):
    """Durable, non-secret metadata for one user-owned provider OAuth profile."""

    __tablename__ = "provider_oauth_profiles"

    oauth_profile_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    provider = Column(String(120), nullable=False)
    auth_mode = Column(String(120), nullable=False, default="oauth")
    profile_id = Column(String(128), nullable=False, default="default")

    display_name = Column(String(255), nullable=False)
    provider_account_id = Column(String(255), nullable=True)
    provider_email = Column(String(320), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    priority = Column(Integer, nullable=False, default=100)
    note = Column(Text, nullable=True)
    profile_metadata = Column("metadata", JSONType(), nullable=False, default=dict)

    last_connected_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="provider_oauth_profiles")

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "profile_id",
            name="uq_provider_oauth_profiles_identity",
        ),
        Index("idx_provider_oauth_profiles_user_provider", "user_id", "provider"),
        Index("idx_provider_oauth_profiles_enabled", "enabled"),
    )
