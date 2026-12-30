from __future__ import annotations

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import UUIDType


class ProviderOAuthAccountAffinity(Base):
    """Durable OAuth account pin for invocation/session/continuation runtime scopes."""

    __tablename__ = "provider_oauth_account_affinities"

    affinity_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    provider = Column(String(120), nullable=False)
    auth_mode = Column(String(120), nullable=False, default="oauth")
    model = Column(String(255), nullable=False, default="")
    policy_key = Column(String(255), nullable=False, default="default")
    scope_type = Column(String(40), nullable=False)
    scope_id = Column(String(512), nullable=False)
    profile_id = Column(String(120), nullable=False)
    oauth_profile_id = Column(UUIDType(), nullable=False)
    provider_account_id = Column(String(512), nullable=True)

    last_selected_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    previous_profile_id = Column(String(120), nullable=True)
    failover_count = Column(Integer, nullable=False, default=0)
    last_failover_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "model",
            "policy_key",
            "scope_type",
            "scope_id",
            name="uq_provider_oauth_account_affinity_scope",
        ),
        Index(
            "idx_provider_oauth_account_affinity_scope",
            "user_id",
            "provider",
            "auth_mode",
            "scope_type",
            "scope_id",
        ),
    )
