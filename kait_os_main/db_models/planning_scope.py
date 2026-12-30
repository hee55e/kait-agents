"""Dedicated planning scope persistence model."""

from __future__ import annotations

from sqlalchemy import Column, DateTime, ForeignKey, String, func

from .database import Base
from .types import JSONType, UUIDType


class PlanningScope(Base):
    """Persistent plan storage per resolved planning scope key with active projection plus preserved plan history."""

    __tablename__ = "planning_scopes"

    scope_key = Column(String, primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=True)
    ai_instance_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=True)
    execution_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="CASCADE"), nullable=True)
    plan_data = Column(JSONType(), nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
    )
