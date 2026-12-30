from __future__ import annotations

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class ProviderOAuthRuntimeState(Base):
    """Durable, non-secret execution health for one user-owned OAuth account."""

    __tablename__ = "provider_oauth_runtime_states"

    runtime_state_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    provider = Column(String(120), nullable=False)
    auth_mode = Column(String(120), nullable=False, default="oauth")
    profile_id = Column(String(128), nullable=False, default="default")

    terminal_status = Column(String(32), nullable=True)
    cooldown_until = Column(DateTime(timezone=True), nullable=True)
    last_error_code = Column(String(160), nullable=True)
    last_error_message = Column(Text, nullable=True)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    last_failure_at = Column(DateTime(timezone=True), nullable=True)
    success_count = Column(Integer, nullable=False, default=0)
    failure_count = Column(Integer, nullable=False, default=0)
    backoff_level = Column(Integer, nullable=False, default=0)
    model_states = Column(JSONType(), nullable=False, default=dict)
    recent_request_buckets = Column(JSONType(), nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User")

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "profile_id",
            name="uq_provider_oauth_runtime_identity",
        ),
        Index("idx_provider_oauth_runtime_user_provider", "user_id", "provider"),
        Index("idx_provider_oauth_runtime_cooldown", "cooldown_until"),
        Index("idx_provider_oauth_runtime_terminal", "terminal_status"),
    )
