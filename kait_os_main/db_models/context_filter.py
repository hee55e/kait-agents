# 파일명: db_models/context_filter.py

import uuid

from sqlalchemy import Column, ForeignKey, String

from .database import Base
from .types import JSONType, UUIDType


class ContextFilter(Base):
    """
    AI의 '인식'을 구성하는 컨텍스트 필터 모델.
    각 필터는 AI에게 무엇을, 어떻게 보여줄지를 정의하는 독립된 부품입니다.
    """

    __tablename__ = "context_filters"

    filter_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    # null 허용: 시스템 기본 필터용 (글로벌 필터)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=True, index=True)

    # 시스템 전체에서 고유
    name = Column(String, nullable=False, unique=True)
    description = Column(String)

    # 이 필터가 어떤 로직을 실행할지 정의 (e.g., 'system_prompt', 'chat_history')
    filter_type = Column(String, nullable=False, index=True)

    # 필터별 세부 설정 (e.g., chat_history의 limit, RAG의 검색 대상 등)
    config = Column(JSONType(), nullable=False, default=dict)
