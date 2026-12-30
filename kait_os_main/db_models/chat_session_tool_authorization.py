from __future__ import annotations

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, SmallInteger, Text

from .database import Base
from .types import JSONType, UUIDType


class ChatSessionToolAuthorizationOverride(Base):
    """Revisioned sparse tool-authorization policy owned by one chat session."""

    __tablename__ = "chat_session_tool_authorization_overrides"

    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    schema_version = Column(SmallInteger, nullable=False, default=1)
    revision = Column(BigInteger, nullable=False)
    rules = Column(JSONType(), nullable=False, default=list)
    digest = Column(Text, nullable=False)
    # Canonical ISO-8601 text is persisted verbatim because updated_at is part
    # of the authenticated document digest. Database timestamp coercion (most
    # notably SQLite timezone loss) would otherwise invalidate the document.
    updated_at = Column(Text, nullable=False)
    updated_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    __table_args__ = (
        CheckConstraint("schema_version = 1", name="ck_session_tool_authorization_schema_v1"),
        CheckConstraint("revision >= 1", name="ck_session_tool_authorization_revision_positive"),
    )
