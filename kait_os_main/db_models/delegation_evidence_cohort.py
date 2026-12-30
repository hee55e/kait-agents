from __future__ import annotations

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func

from .database import Base
from .types import JSONType, UUIDType


class DelegationEvidenceCohort(Base):
    """Durable completeness and synthesis state for one delegated evidence set."""

    __tablename__ = "delegation_evidence_cohorts"

    cohort_id = Column(UUIDType(), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    parent_session_id = Column(
        UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_execution_id = Column(
        UUIDType(), ForeignKey("execution_states.execution_id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False, index=True
    )

    required_slot_ids = Column(JSONType(), nullable=False)
    completion_owner = Column(String(40), nullable=False, default="synthesis")
    completion_policy = Column(String(40), nullable=False, default="all_terminal")
    evidence_state = Column(String(40), nullable=False, default="incomplete", index=True)
    contradiction_state = Column(String(40), nullable=False, default="unchecked")
    synthesis_status = Column(String(40), nullable=False, default="pending", index=True)
    synthesis_revision = Column(Integer, nullable=False, default=0)
    synthesis_execution_id = Column(UUIDType(), nullable=True, unique=True)
    synthesis_error = Column(JSONType(), nullable=True)
    integrated_at = Column(DateTime(timezone=True), nullable=True)
    collection_status = Column(String(40), nullable=False, default="not_applicable", index=True)
    collected_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "ix_delegation_evidence_cohorts_session_state",
            "user_id",
            "parent_session_id",
            "evidence_state",
            "synthesis_status",
        ),
        CheckConstraint(
            "completion_policy IN ('all_terminal')",
            name="ck_delegation_evidence_cohorts_completion_policy",
        ),
        CheckConstraint(
            "completion_owner IN ('synthesis', 'manual_collection')",
            name="ck_delegation_evidence_cohorts_completion_owner",
        ),
        CheckConstraint(
            "evidence_state IN ('incomplete', 'collected', 'ready', 'inconsistent')",
            name="ck_delegation_evidence_cohorts_evidence_state",
        ),
        CheckConstraint(
            "contradiction_state IN ('unchecked', 'resolved', 'unresolved')",
            name="ck_delegation_evidence_cohorts_contradiction_state",
        ),
        CheckConstraint(
            "synthesis_status IN ('pending', 'claimed', 'integrated', 'failed')",
            name="ck_delegation_evidence_cohorts_synthesis_status",
        ),
        CheckConstraint(
            "collection_status IN ('not_applicable', 'pending', 'collected')",
            name="ck_delegation_evidence_cohorts_collection_status",
        ),
    )


class DelegationEvidenceSlot(Base):
    """One worker-owned evidence slot within a delegation cohort."""

    __tablename__ = "delegation_evidence_slots"

    cohort_id = Column(
        UUIDType(),
        ForeignKey("delegation_evidence_cohorts.cohort_id", ondelete="CASCADE"),
        primary_key=True,
    )
    slot_id = Column(String(120), primary_key=True)
    ticket_id = Column(
        UUIDType(), ForeignKey("execution_states.execution_id", ondelete="CASCADE"), nullable=True
    )
    worker_ai_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False
    )
    required = Column(Boolean, nullable=False, default=True)
    item_index = Column(Integer, nullable=True)
    launch_state = Column(String(40), nullable=False, default="launched", index=True)
    launch_error = Column(JSONType(), nullable=True)
    state = Column(String(40), nullable=False, default="pending", index=True)
    worker_status = Column(String(50), nullable=True)
    result_digest = Column(String(128), nullable=True)
    result_ssot = Column(JSONType(), nullable=True)
    evidence_payload = Column(JSONType(), nullable=True)
    reported_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("ticket_id", name="uq_delegation_evidence_slots_ticket_id"),
        Index("ix_delegation_evidence_slots_cohort_state", "cohort_id", "required", "state"),
        UniqueConstraint("cohort_id", "item_index", name="uq_delegation_evidence_slots_cohort_item_index"),
        CheckConstraint(
            "launch_state IN ('planned', 'launched', 'launch_failed')",
            name="ck_delegation_evidence_slots_launch_state",
        ),
        CheckConstraint(
            "state IN ('pending', 'reported', 'validated', 'rejected', 'unavailable')",
            name="ck_delegation_evidence_slots_state",
        ),
    )
