# Binding API Router
"""
POST /api/v1/binding/fill - Binding AI "빈 칸 채우기" 엔드포인트

Reference: docs/BINDING_AI_ARCHITECTURE.md - Section 4.1
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from kait_os_main.core.binding import (
    BindingContext,
    BindingRequest,
    BindingService,
)
from kait_os_main.core.viewport.context_envelope import ViewportContextEnvelope
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user, get_current_active_user_sse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Binding"])


# ============================================================================
# Request/Response Schemas (API layer)
# ============================================================================


class BindingFillRequest(BaseModel):
    """API 요청 스키마."""

    intent: str = Field(..., description="사용자의 의도 (자연어). 예: '네이버 주소', '이어서 써줘'")

    viewport_id: str | None = Field(default=None, description="Viewport 인스턴스 ID")

    viewport_type: str | None = Field(default=None, description="Viewport 타입 (예: 'browser', 'terminal', 'file')")

    # Optional focus element
    focus_element: dict[str, Any] | None = Field(default=None, description="포커스된 요소 정보")

    # Optional viewport state
    state: dict[str, Any] | None = Field(default=None, description="Viewport 상태 데이터")

    # Optional screenshot (Base64)
    screenshot_base64: str | None = Field(default=None, description="Viewport 스크린샷 (Base64 인코딩)")

    # Optional AI selection
    binding_ai_id: str | None = Field(default=None, description="사용할 AI Instance ID (UUID). None이면 기본 AI 사용.")

    # Optional canonical viewport-authored context
    viewport_context: ViewportContextEnvelope | None = Field(
        default=None,
        description="Viewport가 author한 canonical context envelope. 있으면 유일한 context/attachment owner.",
    )

    # Optional mode
    mode: Literal["fill"] = Field(default="fill", description="실행 모드 (고정): fill")

    # Optional attachments
    attachments: list[dict[str, Any]] = Field(default_factory=list, description="첨부파일 목록")

    @model_validator(mode="after")
    def _normalize_viewport_identity(self) -> "BindingFillRequest":
        if self.viewport_context is not None:
            duplicate_fields = []
            if self.viewport_id is not None:
                duplicate_fields.append("viewport_id")
            if self.viewport_type is not None:
                duplicate_fields.append("viewport_type")
            if self.focus_element is not None:
                duplicate_fields.append("focus_element")
            if self.state is not None:
                duplicate_fields.append("state")
            if self.screenshot_base64 is not None:
                duplicate_fields.append("screenshot_base64")
            if self.attachments:
                duplicate_fields.append("attachments")
            if duplicate_fields:
                duplicates = ", ".join(duplicate_fields)
                raise ValueError(f"viewport_context must be the only context owner. Remove: {duplicates}")

            self.viewport_id = self.viewport_context.viewport.viewport_id or self.viewport_context.viewport.session_id
            self.viewport_type = self.viewport_context.viewport.slot_type
            if not self.viewport_id or not self.viewport_type:
                raise ValueError("viewport_context must include viewport identity")
            return self

        if not self.viewport_id or not self.viewport_type:
            raise ValueError("viewport_id and viewport_type are required when viewport_context is absent")
        return self


class BindingFillResponse(BaseModel):
    """API 응답 스키마."""

    success: bool
    payload: Any | None = None
    payload_type: str | None = None
    error: str | None = None
    is_conversational: bool = False


def _parse_binding_ai_id(raw_binding_ai_id: str | None) -> UUID | None:
    if not raw_binding_ai_id:
        return None
    try:
        return UUID(raw_binding_ai_id)
    except ValueError:
        return None


def _build_binding_request(
    request: BindingFillRequest,
) -> BindingRequest:
    common = {
        "intent": request.intent,
        "binding_ai_id": _parse_binding_ai_id(request.binding_ai_id),
        "mode": request.mode,
        "attachments": request.attachments,
    }
    if request.viewport_context is not None:
        return BindingRequest(
            viewport_context=request.viewport_context,
            **common,
        )

    return BindingRequest(
        context=BindingContext(
            viewport_id=request.viewport_id or "unknown",
            viewport_type=request.viewport_type or "unknown",
            session_id=request.viewport_id,
            focus_element=request.focus_element,
            state=request.state or {},
            screenshot_base64=request.screenshot_base64,
        ),
        **common,
    )


# ============================================================================
# Endpoints
# ============================================================================


@router.post("/fill", response_model=BindingFillResponse)
async def binding_fill(
    request: BindingFillRequest,
    current_user: User = Depends(get_current_active_user),
) -> BindingFillResponse:
    """
    Binding AI "빈 칸 채우기" 엔드포인트.

    사용자의 의도(intent)와 Viewport 맥락(context)을 받아
    빈 칸에 채울 값(payload)을 생성합니다.

    핵심: AI는 "대화"하지 않습니다. "값을 채울" 뿐입니다.

    ## Request Example
    ```json
    {
        "intent": "네이버 주소",
        "viewport_id": "browser_001",
        "viewport_type": "browser",
        "focus_element": {
            "element_id": "search-input",
            "element_type": "input",
            "placeholder": "Search..."
        },
        "state": {
            "url": "https://google.com"
        }
    }
    ```

    ## Response Example
    ```json
    {
        "success": true,
        "payload": "naver.com",
        "payload_type": "text",
        "is_conversational": false
    }
    ```
    """
    try:
        logger.info(
            f"[BindingAPI] Fill request from user {current_user.user_id}: "
            f"viewport={request.viewport_type}, intent={request.intent[:50]}..."
        )

        # 1. API 요청 → BindingRequest 변환
        binding_request = _build_binding_request(request)

        # 2. BindingService 호출
        service = BindingService()
        result = await service.execute(binding_request, user=current_user)

        # 3. 응답 변환
        logger.info(
            f"[BindingAPI] Fill completed: success={result.success}, "
            f"payload_type={result.payload_type}, conversational={result.is_conversational}"
        )

        return BindingFillResponse(
            success=result.success,
            payload=result.payload,
            payload_type=result.payload_type,
            error=result.error,
            is_conversational=result.is_conversational,
        )

    except Exception as e:
        logger.error(f"[BindingAPI] Fill failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Binding fill failed: {str(e)}")


@router.post("/fill/stream")
async def binding_fill_stream(
    request: BindingFillRequest,
    current_user: User = Depends(get_current_active_user_sse),
) -> StreamingResponse:
    """
    Binding AI "빈 칸 채우기" 스트리밍 엔드포인트 (SSE).

    실시간으로 생성되는 텍스트를 스트리밍합니다.
    """
    # 1. API 요청 → BindingRequest 변환
    binding_request = _build_binding_request(request)

    async def event_generator() -> AsyncGenerator[str, None]:
        service = BindingService()
        async for event in service.stream_fill(binding_request, user=current_user):
            # service yields fully formatted SSE strings
            yield event

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/health")
async def binding_health() -> dict[str, str]:
    """Binding API 헬스 체크."""
    return {"status": "ok", "service": "binding"}
