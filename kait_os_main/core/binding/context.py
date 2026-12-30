# Binding Context Definition
"""
BindingContext: canonical viewport context를 Binding prompt용으로 투영한 compat view.

이 구조체는 KAIT OS의 "뉴런 시냅스"와 같습니다.
AI가 "이 빈 칸에 무엇을 채워야 하는가?"를 판단하기 위한
최소한의 필수 정보를 담습니다.

Reference: docs/BINDING_AI_ARCHITECTURE.md - Section 3.1
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


def _pick_first_text(source: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                return normalized
        elif value is not None:
            text = str(value).strip()
            if text:
                return text
    return None


def _coerce_attributes(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


class BindingFocusElement(BaseModel):
    """
    포커스된 요소의 정보.

    Viewport에서 현재 사용자가 포커스하고 있는 요소(input, textarea 등)의
    상세 정보를 담습니다. 이 정보를 통해 AI는 "어떤 빈 칸을 채워야 하는지"를 파악합니다.
    """

    element_id: str | None = Field(default=None, description="요소의 고유 ID (예: 'search-input', 'editor-content')")

    element_type: str | None = Field(
        default=None, description="요소 타입 (예: 'input', 'textarea', 'contenteditable', 'monaco-editor')"
    )

    current_value: str | None = Field(default=None, description="현재 요소에 입력된 값")

    selection_range: tuple[int, int] | None = Field(
        default=None, description="선택 영역 범위 (start, end). None이면 커서 위치는 끝."
    )

    placeholder: str | None = Field(default=None, description="요소의 placeholder 텍스트 (힌트)")

    # 추가 메타데이터
    attributes: dict[str, str] = Field(
        default_factory=dict, description="요소의 추가 속성들 (name, class, aria-label 등)"
    )


class BindingContext(BaseModel):
    """
    Canonical `ViewportContextEnvelope`에서 파생되는 Binding compat view.

    Viewport owner는 이 구조체를 직접 저장하지 않습니다.
    Viewport는 `ViewportContextEnvelope`를 author하고, Binding은 필요할 때만
    이 projection을 만들어 prompt 규격으로 사용합니다.

    각 Viewport 타입별로 state 필드에는 다음과 같은 데이터가 들어올 수 있습니다:

    - Browser: { url, dom_snapshot, screenshot_base64 }
    - Terminal: { cwd, last_output, running_process }
    - File: { file_path, content, language, cursor_line }
    - ToolEditor: { current_schema, validation_errors }
    - Graph: { selected_nodes, selected_edges, execution_state }
    """

    # === Identity ===
    viewport_id: str = Field(..., description="Viewport 인스턴스의 고유 ID")

    viewport_type: str = Field(..., description="Viewport 타입 (예: 'browser', 'terminal', 'file', 'graph')")

    session_id: str | None = Field(default=None, description="Backend Viewport 세션 ID (있는 경우)")

    user_id: UUID | None = Field(default=None, description="사용자 ID")

    # === Focus ===
    focus_element: BindingFocusElement | None = Field(
        default=None, description="현재 포커스된 요소 정보. None이면 전체 Viewport 대상."
    )

    # === Viewport-specific State ===
    state: dict[str, Any] = Field(
        default_factory=dict, description="Viewport별 상태 데이터. 각 Viewport 타입에 따라 다른 구조."
    )

    # === Screenshot (Optional, for Multimodal AI) ===
    screenshot_base64: str | None = Field(
        default=None, description="Viewport 스크린샷 (Base64 인코딩). 멀티모달 AI 사용 시."
    )

    # === Metadata ===
    timestamp: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(), description="Context 생성 시간 (ISO 8601)"
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def from_viewport_context_envelope(
        cls,
        envelope: Any,
        *,
        user_id: UUID | None = None,
    ) -> "BindingContext":
        """
        Build legacy BindingContext from canonical viewport-authored envelope.

        Phase-1 compatibility bridge so existing binding service/router can keep
        using BindingContext while viewport producers converge on one envelope.
        """
        from kait_os_main.core.viewport.context_envelope import ViewportContextEnvelope

        if not isinstance(envelope, ViewportContextEnvelope):
            envelope = ViewportContextEnvelope.model_validate(envelope)

        payload = envelope.to_binding_context_dict(user_id=user_id)
        focus_payload = payload.get("focus_element") or None
        focus_element = None
        if isinstance(focus_payload, dict) and focus_payload:
            focus_element = BindingFocusElement(
                element_id=_pick_first_text(focus_payload, "element_id", "id"),
                element_type=_pick_first_text(focus_payload, "element_type", "tagName", "tag_name", "type"),
                current_value=_pick_first_text(focus_payload, "current_value", "value"),
                placeholder=_pick_first_text(focus_payload, "placeholder"),
                attributes=_coerce_attributes(focus_payload.get("attributes")),
            )

        return cls(
            viewport_id=str(payload.get("viewport_id") or payload.get("session_id") or "unknown"),
            viewport_type=str(payload.get("viewport_type") or "unknown"),
            session_id=payload.get("session_id"),
            user_id=user_id,
            focus_element=focus_element,
            state=payload.get("state") or {},
            screenshot_base64=payload.get("screenshot_base64"),
            timestamp=payload.get("timestamp") or datetime.now(UTC).isoformat(),
        )

    def get_viewport_summary(self) -> str:
        """
        AI 프롬프트에 포함될 요약 정보 생성.
        """
        summary_parts = [
            f"Viewport Type: {self.viewport_type}",
            f"Viewport ID: {self.viewport_id}",
        ]

        if self.focus_element:
            fe = self.focus_element
            summary_parts.append(f"Focused Element: {fe.element_type or 'unknown'} (id={fe.element_id})")
            if fe.current_value:
                # 너무 긴 값은 자르기
                val = fe.current_value[:100] + "..." if len(fe.current_value) > 100 else fe.current_value
                summary_parts.append(f"Current Value: {val}")
            if fe.placeholder:
                summary_parts.append(f"Placeholder: {fe.placeholder}")

        return "\n".join(summary_parts)
