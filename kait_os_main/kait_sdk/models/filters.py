"""
KAIT SDK Filter Models - Context filters and filtering configuration
"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ContextFilterBase(BaseModel):
    """컨텍스트 필터 기본 스키마"""

    name: str = Field(..., min_length=1)
    description: str | None = None
    filter_type: str = Field(..., min_length=1)
    config: dict[str, Any] = {}


class ContextFilterCreate(ContextFilterBase):
    """컨텍스트 필터 생성 요청"""

    pass


class ContextFilterUpdate(ContextFilterBase):
    """컨텍스트 필터 수정 요청"""

    pass


class ContextFilter(ContextFilterBase):
    """컨텍스트 필터 응답"""

    filter_id: UUID
    user_id: UUID | None

    model_config = ConfigDict(from_attributes=True)
