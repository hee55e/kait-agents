from __future__ import annotations

from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)

from kait_os_main.db_models.database import Base

from .types import JSONType, UUIDType


class GenerateTask(Base):
    """Generate-owned durable lifecycle/result/obligation ledger.

    ``task_id`` is the canonical KAIT Generate task identity. Provider-local
    task ids, graph execution ids, worker job ids, and Studio block ids are only
    references/projections stored on or derived from this row.
    """

    __tablename__ = "generate_tasks"

    task_id = Column(UUIDType(), primary_key=True, default=uuid4)

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="SET NULL"), nullable=True, index=True)
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True, index=True
    )
    execution_id = Column(
        UUIDType(), ForeignKey("execution_states.execution_id", ondelete="SET NULL"), nullable=True, index=True
    )

    scope = Column(String(40), nullable=False, default="user")
    scope_key = Column(String(255), nullable=True, index=True)
    idempotency_key = Column(String(255), nullable=True)

    status = Column(String(50), nullable=False, default="accepted", index=True)
    status_reason = Column(String(120), nullable=True)
    status_version = Column(Integer, nullable=False, default=1)

    from_modality = Column(String(30), nullable=False)
    to_modality = Column(String(30), nullable=False)
    transform = Column(String(80), nullable=False, index=True)

    binding_set_ref = Column(String(255), nullable=True)
    binding_snapshot = Column(JSONType(), nullable=True, default=dict)
    selected_engine_id = Column(String(255), nullable=True)
    route_id = Column(String(255), nullable=True, index=True)
    target_type = Column(String(80), nullable=True)
    target_ref = Column(String(255), nullable=True)
    dependency_manual_name = Column(String(255), nullable=True)
    route_snapshot = Column(JSONType(), nullable=True, default=dict)

    request_payload = Column(JSONType(), nullable=False, default=dict)
    source_snapshot = Column(JSONType(), nullable=True, default=list)
    mapped_args_snapshot = Column(JSONType(), nullable=True, default=dict)

    provider_task = Column(JSONType(), nullable=True, default=dict)
    provider_status = Column(String(120), nullable=True, index=True)
    provider_attempts = Column(Integer, nullable=False, default=0)
    last_provider_payload = Column(JSONType(), nullable=True)

    result_payload = Column(JSONType(), nullable=True)
    result_digest = Column(JSONType(), nullable=True)
    error_info = Column(JSONType(), nullable=True)

    terminal_notification_state = Column(String(20), nullable=False, default="not_required", server_default="not_required")
    terminal_notification_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    terminal_notification_last_error = Column(Text, nullable=True)
    terminal_notification_claim_token = Column(String(64), nullable=True)
    terminal_notification_next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    terminal_notified_at = Column(DateTime(timezone=True), nullable=True)

    lease_owner = Column(String(255), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    cancel_requested_at = Column(DateTime(timezone=True), nullable=True)
    retry_count = Column(Integer, nullable=False, default=0)
    retry_of_task_id = Column(UUIDType(), ForeignKey("generate_tasks.task_id", ondelete="SET NULL"), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    queued_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    materializing_at = Column(DateTime(timezone=True), nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    result_seen_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "terminal_notification_state IN ('not_required', 'pending', 'delivering', 'delivered', 'exhausted')",
            name="ck_generate_tasks_terminal_notification_state",
        ),
        CheckConstraint(
            "terminal_notification_attempts >= 0",
            name="ck_generate_tasks_terminal_notification_attempts_nonnegative",
        ),
        UniqueConstraint("user_id", "idempotency_key", name="uq_generate_tasks_user_idempotency"),
        Index("ix_generate_tasks_user_created", "user_id", "created_at"),
        Index("ix_generate_tasks_user_status_created", "user_id", "status", "created_at"),
        Index("ix_generate_tasks_scope_status_created", "scope_key", "status", "created_at"),
        Index("ix_generate_tasks_session_status_created", "session_id", "status", "created_at"),
        Index(
            "ix_generate_tasks_terminal_notification_due",
            "terminal_notification_state",
            "terminal_notification_next_attempt_at",
        ),
        Index("ix_generate_tasks_route_created", "route_id", "created_at"),
    )
