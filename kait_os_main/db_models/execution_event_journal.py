from __future__ import annotations

from uuid import uuid4

from sqlalchemy import Column, DateTime, Index, Integer, String, UniqueConstraint, func

from .database import Base
from .types import JSONType, UUIDType


class ExecutionEventJournal(Base):
    """Append-only execution event ledger."""

    __tablename__ = "execution_event_journal"

    journal_id = Column(UUIDType(), primary_key=True, default=uuid4)

    execution_id = Column(UUIDType(), nullable=False, comment="Execution-local ledger owner")
    session_id = Column(UUIDType(), nullable=True, comment="Associated chat session")
    ai_instance_id = Column(UUIDType(), nullable=True, comment="Associated AI instance")
    user_id = Column(UUIDType(), nullable=True, comment="Associated user")

    turn_id = Column(String(64), nullable=True, comment="Conversation turn trace key")
    stream_id = Column(String(255), nullable=True, comment="Conversation stream grouping key")
    seq = Column(Integer, nullable=False, comment="Monotonic sequence within one execution")

    event_type = Column(String(80), nullable=False, comment="Normalized journal event type")
    source = Column(
        String(80),
        nullable=False,
        default="execution_runtime",
        server_default="execution_runtime",
        comment="Write boundary owner",
    )
    payload = Column(JSONType(), nullable=False, comment="Versioned event envelope")
    idempotency_key = Column(String(255), nullable=True, comment="Duplicate suppression key")

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="Append time")

    __table_args__ = (
        UniqueConstraint("execution_id", "seq", name="uq_execution_event_journal_execution_seq"),
        UniqueConstraint(
            "execution_id",
            "idempotency_key",
            name="uq_execution_event_journal_execution_idempotency",
        ),
        Index("ix_execution_event_journal_execution_created", "execution_id", "created_at"),
        Index("ix_execution_event_journal_session_created", "session_id", "created_at"),
        Index("ix_execution_event_journal_execution_event_type_created", "execution_id", "event_type", "created_at"),
        Index(
            "ix_execution_event_journal_background_created",
            "created_at",
            "journal_id",
            postgresql_include=["execution_id", "event_type"],
            postgresql_where=(
                "event_type IN ('tool_background_task', 'shell_background_task')"
            ),
        ),
    )
