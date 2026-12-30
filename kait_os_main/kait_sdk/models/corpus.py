"""
KAIT SDK Corpus Models - Neural Imprint and knowledge base
"""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class NeuralImprintCreate(BaseModel):
    """Neural Imprint 생성 요청"""

    imprint_type: str
    name: str
    content: str | None = None
    imprint_metadata: dict[str, Any] = Field(default_factory=dict)
    context_projection: Literal["content", "index", "none"] = "index"
    processor_id: UUID | None = None  # URL 파라미터로 전달될 수도 있음


class NeuralImprintUpdate(BaseModel):
    """Neural Imprint 수정 요청"""

    imprint_type: str | None = None
    name: str | None = None
    content: str | None = None
    imprint_metadata: dict[str, Any] | None = None
    context_projection: Literal["content", "index", "none"] | None = None


class NeuralImprint(BaseModel):
    """Neural Imprint"""

    imprint_id: UUID
    user_id: UUID
    processor_id: UUID
    imprint_type: str
    name: str
    content: str | None = None
    imprint_metadata: dict[str, Any] = Field(default_factory=dict)
    context_projection: Literal["content", "index", "none"] = "index"

    model_config = ConfigDict(from_attributes=True)
