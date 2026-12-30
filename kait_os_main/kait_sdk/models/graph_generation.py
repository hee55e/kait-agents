"""
KAIT SDK Graph Generation Models
"""

from typing import Any
from pydantic import BaseModel, Field


class GenerateGraphRequest(BaseModel):
    description: str = Field(..., description="AI가 수행할 작업에 대한 자연어 설명")
    category: str | None = Field(None, description="AI 카테고리")
    provider: str | None = Field("openai", description="사용할 LLM 프로바이더")
    model: str | None = Field("gpt-4o", description="사용할 LLM 모델")
    max_refinements: int | None = Field(3, ge=1, le=5, description="최대 재시도 횟수")


class ValidationIssueResponse(BaseModel):
    severity: str
    code: str
    message: str
    location: str | None = None
    suggestion: str | None = None


class GenerateGraphResponse(BaseModel):
    is_valid: bool
    cognitive_pipeline: dict[str, Any] | None
    validation_issues: list[ValidationIssueResponse]
    quality_prediction: dict[str, Any]
    refinement_attempts: int


class ValidateGraphRequest(BaseModel):
    cognitive_pipeline: dict[str, Any] = Field(..., description="검증할 그래프 JSON")


class ValidateGraphResponse(BaseModel):
    is_valid: bool
    issues: list[ValidationIssueResponse]


class RelayoutRequest(BaseModel):
    cognitive_pipeline: dict[str, Any] = Field(..., description="레이아웃을 적용할 그래프 JSON")


class RelayoutResponse(BaseModel):
    cognitive_pipeline: dict[str, Any] = Field(..., description="좌표가 계산된 그래프 JSON")
    layout_applied: bool = Field(..., description="레이아웃 적용 성공 여부")
