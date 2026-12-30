import uuid

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class GovernanceModeAssignment(Base):
    """User/session scoped Governance Mode assignment.

    MVP scope is one supervisor mode actor assigned to one target AI inside one
    personal session. This table owns policy/config, not completed history.
    """

    __tablename__ = "governance_mode_assignments"

    assignment_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)

    scope_type = Column(String(32), nullable=False, default="session")
    scope_id = Column(UUIDType(), nullable=False, index=True)

    mode_id = Column(String(64), nullable=False, index=True, default="supervisor")
    enabled = Column(Boolean, nullable=False, default=True)

    target_config = Column(JSONType(), nullable=False, default=dict)
    actor_config = Column(JSONType(), nullable=False, default=dict)
    context_config = Column(JSONType(), nullable=False, default=dict)
    decision_config = Column(JSONType(), nullable=False, default=dict)
    guard_config = Column(JSONType(), nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "scope_type",
            "scope_id",
            "mode_id",
            name="uq_governance_assignments_user_scope_mode",
        ),
        Index("idx_governance_assignments_user_scope", "user_id", "scope_type", "scope_id"),
        Index("idx_governance_assignments_mode_enabled", "mode_id", "enabled"),
    )


class GovernanceModeDecision(Base):
    """Audit row for one Governance Mode decision.

    MVP stores the decision and effect status in one row. A separate effect table
    is intentionally deferred until one decision can create multiple effects.
    """

    __tablename__ = "governance_mode_decisions"

    decision_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    assignment_id = Column(
        UUIDType(),
        ForeignKey("governance_mode_assignments.assignment_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(UUIDType(), nullable=False, index=True)
    mode_id = Column(String(64), nullable=False, index=True, default="supervisor")

    target_ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    mode_ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    trigger_type = Column(String(80), nullable=False, default="post_turn_completed")
    trigger_ref = Column(JSONType(), nullable=False, default=dict)

    action = Column(String(32), nullable=False)
    confidence = Column(Float, nullable=True)
    reason = Column(Text, nullable=True)
    message_payload = Column(JSONType(), nullable=True)

    cycle_index = Column(Integer, nullable=False, default=0)
    status = Column(String(32), nullable=False, default="decided")

    raw_output = Column(JSONType(), nullable=True)
    error_info = Column(JSONType(), nullable=True)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)

    __table_args__ = (
        Index("idx_governance_decisions_session_created", "session_id", "created_at"),
        Index("idx_governance_decisions_assignment_created", "assignment_id", "created_at"),
        Index("idx_governance_decisions_target_created", "target_ai_instance_id", "created_at"),
        Index("idx_governance_decisions_mode_action_created", "mode_id", "action", "created_at"),
    )
