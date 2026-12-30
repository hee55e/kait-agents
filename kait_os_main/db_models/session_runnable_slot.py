from __future__ import annotations

from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)

from .database import Base
from .types import JSONType, UUIDType


class SessionRunnableSingleflightControl(Base):
    """Database-owned rollout fence for session runnable-slot enforcement."""

    __tablename__ = "session_runnable_singleflight_control"

    singleton_id = Column(Integer, primary_key=True, default=1)
    mode = Column(String(24), nullable=False, default="hold")
    migration_run_id = Column(UUIDType(), nullable=True)
    source_revision = Column(String(128), nullable=True)
    reconciled_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "singleton_id = 1",
            name="ck_session_runnable_singleflight_control_singleton",
        ),
        CheckConstraint(
            "mode IN ('hold', 'enforcing')",
            name="ck_session_runnable_singleflight_control_mode",
        ),
    )


class SessionRunnableSlot(Base):
    """Single relational runnable owner for one user/session/AI scope."""

    __tablename__ = "session_runnable_slots"

    user_id = Column(
        UUIDType(),
        ForeignKey("users.user_id", ondelete="RESTRICT"),
        primary_key=True,
    )
    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="RESTRICT"),
        primary_key=True,
    )
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="RESTRICT"),
        primary_key=True,
    )

    state = Column(String(24), nullable=False, default="vacant")
    owner_execution_id = Column(
        UUIDType(),
        ForeignKey("execution_states.execution_id", ondelete="RESTRICT"),
        nullable=True,
    )
    owner_lease_owner = Column(String(255), nullable=True)
    owner_process_generation = Column(String(36), nullable=True)
    owner_epoch = Column(
        BigInteger().with_variant(Integer(), "sqlite"),
        nullable=False,
        default=0,
    )

    claimed_at = Column(DateTime(timezone=True), nullable=True)
    released_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "owner_execution_id",
            name="uq_session_runnable_slots_owner_execution_id",
        ),
        CheckConstraint(
            "owner_epoch >= 0",
            name="ck_session_runnable_slots_owner_epoch_nonnegative",
        ),
        CheckConstraint(
            "state IN ('vacant', 'owned', 'quarantined')",
            name="ck_session_runnable_slots_state",
        ),
        CheckConstraint(
            "((state = 'owned' "
            "AND owner_execution_id IS NOT NULL "
            "AND owner_lease_owner IS NOT NULL "
            "AND owner_process_generation IS NOT NULL "
            "AND owner_epoch > 0 "
            "AND claimed_at IS NOT NULL) "
            "OR (state IN ('vacant', 'quarantined') "
            "AND owner_execution_id IS NULL "
            "AND owner_lease_owner IS NULL "
            "AND owner_process_generation IS NULL))",
            name="ck_session_runnable_slots_owner_consistency",
        ),
    )


class SessionRunnableSlotConflict(Base):
    """Append-only preservation record for unresolved legacy slot ownership."""

    __tablename__ = "session_runnable_slot_conflicts"

    conflict_id = Column(UUIDType(), primary_key=True, default=uuid4)
    migration_run_id = Column(UUIDType(), nullable=False)
    user_id = Column(UUIDType(), nullable=False)
    session_id = Column(UUIDType(), nullable=False)
    ai_instance_id = Column(UUIDType(), nullable=False)
    detected_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    observed_execution_ids = Column(JSONType(), nullable=False)
    observed_rows = Column(JSONType(), nullable=False)
    reason = Column(String(80), nullable=False)
    resolution_state = Column(String(24), nullable=False, default="unresolved")
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolution_owner = Column(String(255), nullable=True)
    resolution_evidence = Column(JSONType(), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "resolution_state IN ('unresolved', 'resolved')",
            name="ck_session_runnable_slot_conflicts_resolution_state",
        ),
        CheckConstraint(
            "((resolution_state = 'unresolved' AND resolved_at IS NULL) "
            "OR (resolution_state = 'resolved' AND resolved_at IS NOT NULL "
            "AND resolution_owner IS NOT NULL))",
            name="ck_session_runnable_slot_conflicts_resolution_consistency",
        ),
    )
