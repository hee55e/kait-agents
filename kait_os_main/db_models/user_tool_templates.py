# 파일명: db_models/user_tool_templates.py
# 사용자별 도구 세트 템플릿(플레이리스트) 저장 모델

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class UserToolTemplate(Base):
    """
    사용자별 도구 세트 템플릿

    목적:
    - Tool Browser에서 선택한 도구 목록을 카테고리 단위로 재사용
    - "유튜브 재생목록" 같은 사용자 정의 도구 묶음 관리
    """

    __tablename__ = "user_tool_templates"

    template_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    name = Column(String(120), nullable=False)
    category = Column(String(120), nullable=False, default="general")
    description = Column(Text, nullable=True)
    tool_names = Column(JSONType(), nullable=False, default=list)

    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="tool_templates")

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_user_tool_templates_user_name"),
        Index("idx_user_tool_templates_user_id", "user_id"),
        Index("idx_user_tool_templates_category", "category"),
        Index("idx_user_tool_templates_is_active", "is_active"),
    )

    def __repr__(self) -> str:
        return f"<UserToolTemplate(name='{self.name}', user_id={self.user_id})>"
