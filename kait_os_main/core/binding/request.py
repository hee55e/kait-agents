# Binding Request Definition
"""
BindingRequest: Binding AI 호출 요청.

Intent + Context → Payload

핵심: AI/세션 하드코딩 금지.
binding_ai_id는 Optional이며, 사용자가 Gallery에서 선택한 AI를 사용합니다.
지정하지 않으면 시스템 기본 AI를 사용합니다.

Reference: docs/BINDING_AI_ARCHITECTURE.md - Section 3.2
"""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kait_os_main.core.binding.context import BindingContext, BindingFocusElement
from kait_os_main.core.viewport.context_envelope import ViewportContextEnvelope
from kait_os_main.utils.text_truncation import truncate_text_middle


class BindingRequest(BaseModel):
    """
    Binding AI 호출 요청.

    핵심 필드:
    - intent: 사용자의 의도 (자연어)
    - viewport_context: Viewport가 author한 canonical context envelope

    선택 필드:
    - binding_ai_id: 사용할 AI (없으면 기본 AI)
    - mode: fill(값 채우기)
    """

    # === Required ===
    intent: str = Field(..., description="사용자의 의도 (자연어 또는 명령어). 예: '네이버 주소', '이어서 써줘'")

    viewport_context: ViewportContextEnvelope = Field(
        ...,
        description="Viewport가 author한 canonical context envelope. Binding 내부 저장 owner.",
    )

    context_origin: Literal["viewport_authored", "legacy_bridge"] = Field(
        default="viewport_authored",
        exclude=True,
        repr=False,
        description="Internal owner origin. legacy_bridge only exists for legacy input normalization.",
    )

    # === Optional: AI Selection (하드코딩 금지!) ===
    binding_ai_id: UUID | None = Field(default=None, description="사용할 AI Instance ID. None이면 시스템 기본 AI 사용.")

    session_id: str | None = Field(default=None, description="대화 세션 ID. 히스토리 유지가 필요한 경우 사용.")

    # === Optional: Execution Control ===
    mode: Literal["fill"] = Field(default="fill", description="실행 모드 (고정): fill")

    max_tokens: int | None = Field(default=None, description="응답 최대 토큰 수. None이면 AI 기본값 사용.")

    timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0, description="타임아웃 (초). 1-300 사이.")

    # === Optional: Multimodal Attachments ===
    attachments: list[dict[str, Any]] = Field(
        default_factory=list, description="추가 첨부파일 (이미지, 파일 등). UCF 형식."
    )

    model_config = ConfigDict()

    @model_validator(mode="before")
    @classmethod
    def _normalize_viewport_context_owner(cls, value: Any) -> Any:
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            return value

        payload = dict(value)
        raw_viewport_context = payload.get("viewport_context")
        raw_context = payload.pop("context", None)

        if raw_viewport_context is not None and raw_context is not None:
            raise ValueError("Provide either viewport_context or legacy context, not both.")

        if raw_viewport_context is not None:
            if payload.get("attachments"):
                raise ValueError(
                    "viewport_context owns attachments. Remove non-empty top-level attachments."
                )
            payload["context_origin"] = "viewport_authored"
            return payload

        if raw_context is None:
            raise ValueError("viewport_context is required when legacy context is absent.")

        context = raw_context if isinstance(raw_context, BindingContext) else BindingContext.model_validate(raw_context)
        payload["viewport_context"] = ViewportContextEnvelope.from_binding_context_dict(
            context.model_dump(mode="python"),
            profile=str(payload.get("mode") or "fill"),
        )
        payload["context_origin"] = "legacy_bridge"
        return payload

    @model_validator(mode="after")
    def _validate_context_owner(self) -> "BindingRequest":
        if self.viewport_context is None:
            raise ValueError("viewport_context is required.")
        return self

    @property
    def context(self) -> BindingContext:
        return BindingContext.from_viewport_context_envelope(self.viewport_context)

    @property
    def viewport_id(self) -> str:
        viewport = self.viewport_context.viewport
        return viewport.viewport_id or viewport.session_id

    @property
    def viewport_type(self) -> str:
        return self.viewport_context.viewport.slot_type

    @property
    def state(self) -> dict[str, Any]:
        return self.viewport_context.state

    @property
    def focus_element(self) -> BindingFocusElement | None:
        return self.context.focus_element

    def set_focus_element(self, focus_element: BindingFocusElement | None) -> None:
        self.viewport_context.focus_element = (
            focus_element.model_dump(mode="python") if focus_element is not None else None
        )

    def get_prompt_context(self) -> str:
        """
        AI 프롬프트에 포함될 요청 컨텍스트 문자열 생성.
        """
        context = self.context
        parts = [
            "=== User Intent ===",
            self.intent,
            "",
            "=== Viewport Context ===",
            context.get_viewport_summary(),
        ]

        # 상태 정보 추가 (있으면)
        if self.state:
            parts.append("")
            parts.append("=== Viewport State ===")
            # 상태는 JSON으로 덤프하되, 너무 길면 자르기
            import json

            state_str = json.dumps(self.state, ensure_ascii=False, indent=2)
            if len(state_str) > 2000:
                state_str = truncate_text_middle(state_str, max_chars=2000)
            parts.append(state_str)

        return "\n".join(parts)
