"""
KAIT SDK Binding Models
"""

from typing import Any, Literal
from pydantic import BaseModel, Field


class BindingFillRequest(BaseModel):
    intent: str = Field(..., description="사용자의 의도 (자연어)")
    viewport_id: str = Field(..., description="Viewport 인스턴스 ID")
    viewport_type: str = Field(..., description="Viewport 타입 (browser, terminal, file 등)")
    focus_element: dict[str, Any] = Field(default_factory=dict, description="포커스된 요소 정보")
    state: dict[str, Any] = Field(default_factory=dict, description="Viewport 상태 데이터")
    screenshot_base64: str | None = Field(default=None, description="Viewport 스크린샷 (Base64)")
    binding_ai_id: str | None = Field(default=None, description="사용할 AI Instance ID (UUID)")
    mode: Literal["fill"] = Field(default="fill", description="실행 모드 (고정): fill")
    attachments: list[dict[str, Any]] = Field(default_factory=list, description="첨부파일 목록")


class BindingFillResponse(BaseModel):
    success: bool
    payload: Any | None = None
    payload_type: str | None = None
    error: str | None = None
    is_conversational: bool = False
