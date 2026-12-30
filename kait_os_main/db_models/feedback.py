"""Owner-scoped shared feedback inbox; native and connector use this aggregate."""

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
from kait_os_main.db_models.types import JSONType, UUIDType


class FeedbackItem(Base):
    __tablename__ = "feedback_items"
    feedback_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    kind = Column(String(20), nullable=False, default="usability")
    area = Column(String(120), nullable=False, default="system")
    status = Column(String(20), nullable=False, default="submitted")
    priority = Column(String(20), nullable=False, default="normal")
    details = Column(JSONType(), nullable=False, default=dict)
    actor = Column(JSONType(), nullable=False, default=dict)
    fingerprint = Column(String(64), nullable=False)
    idempotency_key = Column(String(160), nullable=True)
    duplicate_of = Column(UUIDType(), ForeignKey("feedback_items.feedback_id", ondelete="SET NULL"), nullable=True)
    occurrences = Column(Integer, nullable=False, default=1)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    __table_args__ = (
        CheckConstraint(
            "status IN ('submitted','in_progress','deferred','completed','rejected')", name="ck_feedback_status"
        ),
        CheckConstraint("kind IN ('bug','usability','efficiency','idea')", name="ck_feedback_kind"),
        CheckConstraint("priority IN ('low','normal','high','critical')", name="ck_feedback_priority"),
        CheckConstraint("version >= 1 AND occurrences >= 1", name="ck_feedback_counters"),
        CheckConstraint("duplicate_of IS NULL OR duplicate_of <> feedback_id", name="ck_feedback_not_self_duplicate"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_feedback_idempotency"),
        Index("ix_feedback_inbox", "user_id", "status", "updated_at"),
        Index("ix_feedback_fingerprint", "user_id", "fingerprint"),
    )


class FeedbackEvent(Base):
    __tablename__ = "feedback_events"
    event_id = Column(UUIDType(), primary_key=True, default=uuid4)
    feedback_id = Column(UUIDType(), ForeignKey("feedback_items.feedback_id", ondelete="CASCADE"), nullable=False)
    event_type = Column(String(30), nullable=False)
    content = Column(JSONType(), nullable=False, default=dict)
    actor = Column(JSONType(), nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (Index("ix_feedback_event_history", "feedback_id", "created_at"),)
