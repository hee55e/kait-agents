"""One sparse document per opted-in personal conversation, never a provider cache."""

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, SmallInteger, Text

from .database import Base
from .types import JSONType, UUIDType


class ChatSessionPromptPin(Base):
    __tablename__ = "chat_session_prompt_pins"

    session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), primary_key=True)
    updated_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    ai_instance_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False)
    schema_version = Column(SmallInteger, nullable=False, default=1)
    revision = Column(BigInteger, nullable=False)
    updated_at = Column(Text, nullable=False)
    document = Column(JSONType(), nullable=False)
    digest = Column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("schema_version = 1", name="ck_session_prompt_pins_schema_v1"),
        CheckConstraint("revision >= 1", name="ck_session_prompt_pins_revision_positive"),
    )
