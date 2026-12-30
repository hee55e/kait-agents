# Binding Result Definition
"""
BindingResult: Binding AI의 응답.

핵심: 이것은 "대화"가 아닙니다.
Payload는 그대로 빈 칸에 들어갈 "값"이거나, 즉시 실행될 "액션"입니다.

AI는 "대답"하지 않습니다. "채울" 뿐입니다.

Reference: docs/BINDING_AI_ARCHITECTURE.md - Section 3.3
"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class BindingAction(BaseModel):
    """
    Binding AI가 수행할 액션.

    Action 모드에서 AI가 직접 Viewport를 조작할 때 사용됩니다.
    예: 클릭, 네비게이션, 커맨드 실행 등.
    """

    action_type: str = Field(..., description="액션 타입. 예: 'type', 'click', 'navigate', 'execute', 'scroll'")

    target: str | None = Field(default=None, description="액션 대상. 예: element_id, file_path, url 등.")

    params: dict[str, Any] = Field(default_factory=dict, description="액션 파라미터. 액션 타입에 따라 다름.")


class BindingResult(BaseModel):
    """
    Binding AI의 응답.

    핵심: 이것은 "대화"가 아닙니다.

    - Fill 모드: payload 필드에 빈 칸에 들어갈 "값"
    - Action 모드: actions 필드에 실행할 "액션" 목록
    - Suggest 모드: suggestions 필드에 "제안" 목록
    """

    success: bool = Field(..., description="요청 처리 성공 여부")

    # === Fill Mode: 값 리턴 ===
    payload: Any | None = Field(
        default=None,
        description=(
            "빈 칸에 채워질 값. - str: 텍스트 입력 - dict: JSON 객체 (Tool Editor 등) - bytes: 바이너리 데이터"
        ),
    )

    payload_type: Literal["text", "json", "code", "image_url", "binary"] | None = Field(
        default=None, description="payload의 타입. fill 모드에서 사용."
    )

    # === Action Mode: 액션 실행 ===
    actions: list[BindingAction] = Field(default_factory=list, description="실행할 액션 목록. action 모드에서 사용.")

    # === Suggest Mode: 제안 ===
    suggestions: list[str] = Field(default_factory=list, description="제안 목록. suggest 모드에서 사용.")

    # === Metadata ===
    confidence: float | None = Field(default=None, ge=0.0, le=1.0, description="AI 신뢰도. 0.0-1.0 사이.")

    reasoning: str | None = Field(default=None, description="AI의 추론 과정 (디버그용, UI에 표시 안 함)")

    error: str | None = Field(default=None, description="에러 메시지 (success=False인 경우)")

    # === Validation Flag ===
    is_conversational: bool = Field(default=False, description="응답이 대화체인지 여부 (True면 잘못된 응답!)")

    @classmethod
    def success_fill(cls, payload: Any, payload_type: str = "text") -> "BindingResult":
        """Fill 모드 성공 응답 생성 헬퍼."""
        return cls(
            success=True,
            payload=payload,
            payload_type=payload_type,
        )

    @classmethod
    def success_action(cls, actions: list[BindingAction]) -> "BindingResult":
        """Action 모드 성공 응답 생성 헬퍼."""
        return cls(
            success=True,
            actions=actions,
        )

    @classmethod
    def success_suggest(cls, suggestions: list[str]) -> "BindingResult":
        """Suggest 모드 성공 응답 생성 헬퍼."""
        return cls(
            success=True,
            suggestions=suggestions,
        )

    @classmethod
    def failure(cls, error: str) -> "BindingResult":
        """실패 응답 생성 헬퍼."""
        return cls(
            success=False,
            error=error,
        )

    def validate_non_conversational(self) -> bool:
        """
        응답이 대화체가 아닌지 검증.

        대화체 패턴 감지:
        - "네," / "네!"
        - "안녕하세요"
        - "~드릴게요" / "~할게요"
        - "요청하신" / "말씀하신"

        Returns:
            True if NOT conversational (good), False if conversational (bad)
        """
        if self.payload is None or not isinstance(self.payload, str):
            return True

        conversational_patterns = [
            "네,",
            "네!",
            "안녕",
            "반갑",
            "드릴게요",
            "할게요",
            "드리겠",
            "요청하신",
            "말씀하신",
            "원하시는",
            "도와드리",
            "알려드리",
        ]

        payload_lower = self.payload.lower() if isinstance(self.payload, str) else ""

        for pattern in conversational_patterns:
            if pattern in payload_lower:
                self.is_conversational = True
                return False

        return True
