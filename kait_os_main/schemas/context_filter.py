# 파일명: schemas/context_filter.py

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ContextFilterBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: str | None = None
    filter_type: str = Field(..., min_length=1)
    config: dict[str, Any] = {}


class ContextFilterCreate(ContextFilterBase):
    pass


class ContextFilterUpdate(ContextFilterBase):
    pass


class ContextFilter(ContextFilterBase):
    filter_id: UUID
    user_id: UUID | None

    model_config = ConfigDict(from_attributes=True)
