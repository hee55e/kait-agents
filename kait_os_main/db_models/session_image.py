import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, func

from .database import Base
from .types import UUIDType


class SessionImage(Base):
    """세션 단위로 고정(pinned)되는 이미지 리소스"""

    __tablename__ = "session_images"

    image_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    session_id = Column(UUIDType(), nullable=False, index=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=True)

    filename = Column(String, nullable=True)
    mime = Column(String, nullable=True)
    image_base64 = Column(Text, nullable=False)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
