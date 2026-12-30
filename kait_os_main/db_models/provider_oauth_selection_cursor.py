from __future__ import annotations

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import UUIDType


class ProviderOAuthSelectionCursor(Base):
    """Distributed round-robin cursor scoped to user/provider/auth/model/policy."""

    __tablename__ = "provider_oauth_selection_cursors"

    cursor_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    provider = Column(String(120), nullable=False)
    auth_mode = Column(String(120), nullable=False, default="oauth")
    model = Column(String(255), nullable=False, default="")
    policy_key = Column(String(255), nullable=False, default="default")
    next_index = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "auth_mode",
            "model",
            "policy_key",
            name="uq_provider_oauth_selection_cursor_scope",
        ),
        Index(
            "idx_provider_oauth_selection_cursor_scope",
            "user_id",
            "provider",
            "auth_mode",
            "model",
        ),
    )
