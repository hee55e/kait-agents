from __future__ import annotations

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, PrimaryKeyConstraint, SmallInteger, Text

from .database import Base
from .types import JSONType, UUIDType


class ChatSessionExecutionOverride(Base):
    """Revisioned per-session execution override (model, reasoning effort, approval mode).

    One sparse document per session. A missing row means the session inherits
    the processor default and the normal approval policy.
    """

    __tablename__ = "chat_session_execution_overrides"

    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    schema_version = Column(SmallInteger, nullable=False, default=1)
    revision = Column(BigInteger, nullable=False)
    model_id = Column(Text, nullable=True)
    effort = Column(Text, nullable=True)
    approval_mode = Column(Text, nullable=True)
    digest = Column(Text, nullable=False)
    # Canonical ISO-8601 text, verbatim: updated_at is part of the document digest.
    updated_at = Column(Text, nullable=False)
    updated_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("session_id", name="pk_chat_session_execution_overrides"),
        CheckConstraint("schema_version = 1", name="ck_session_execution_override_schema_v1"),
        CheckConstraint("revision >= 1", name="ck_session_execution_override_revision_positive"),
    )
