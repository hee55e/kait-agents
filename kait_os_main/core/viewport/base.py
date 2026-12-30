"""
BaseViewportSession - 모든 뷰포트 세션의 기본 클래스

각 슬롯 타입(browser, terminal, code 등)은 이 클래스를 상속받아 구현합니다.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.contracts.viewport_authority import build_viewport_authority_state

from .context_envelope import ViewportContextEnvelope


def normalize_identity_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return str(value)
    text = str(value).strip()
    return text or None


def _coerce_uuid_or_text(value: Any) -> UUID | str | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    normalized = normalize_identity_text(value)
    if normalized is None:
        return None
    try:
        return UUID(normalized)
    except (TypeError, ValueError, AttributeError):
        return normalized


class ViewportSessionStatus(str, Enum):
    """세션 상태"""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    ERROR = "error"


class BaseViewportSession(ABC):
    """
    모든 뷰포트 세션의 기본 클래스.

    핵심 책임:
    1. 세션 생명주기 관리 (start/stop)
    2. SSE 스트림 생성 (stream_updates)
    3. 액션 처리 (handle_action)
    4. 상태 스냅샷 제공 (get_state_snapshot)
    """

    def __init__(
        self,
        session_id: str | None = None,
        config: dict[str, Any] | None = None,
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        browser_workspace_id: str | None = None,
        **kwargs,  # 하위 클래스에서 추가 인자 허용
    ):
        self.session_id = session_id or str(uuid4())
        self.config = config or {}
        # user_id는 가능하면 UUID로 정규화하되, 비-UUID 문자열도 유지한다.
        self.user_id: UUID | str | None = _coerce_uuid_or_text(user_id)

        owner_raw = owner_profile_id or self.config.get("owner_profile_id")
        if isinstance(owner_raw, UUID):
            self.owner_profile_id: str | None = str(owner_raw)
        elif isinstance(owner_raw, str):
            owner_normalized = owner_raw.strip()
            self.owner_profile_id = owner_normalized or None
        else:
            self.owner_profile_id = None

        bound_raw = bound_ai_id or self.config.get("bound_ai_id") or self.config.get("bound_ai_instance_id")
        if isinstance(bound_raw, UUID):
            self.bound_ai_id: str | None = str(bound_raw)
        elif isinstance(bound_raw, str):
            bound_normalized = bound_raw.strip()
            self.bound_ai_id = bound_normalized or None
        else:
            self.bound_ai_id = None

        workspace_raw = browser_workspace_id or self.config.get("browser_workspace_id")
        self.browser_workspace_id = normalize_identity_text(workspace_raw)
        if self.browser_workspace_id is not None:
            self.config["browser_workspace_id"] = self.browser_workspace_id

        authority_state = build_viewport_authority_state(
            self.config,
            owner_profile_id=self.owner_profile_id,
            bound_ai_id=self.bound_ai_id,
        )
        self.spatial_mode: str | None = authority_state.get("spatial_mode") if isinstance(authority_state.get("spatial_mode"), str) else None
        self.authority_profile: str | None = authority_state.get("authority_profile") if isinstance(authority_state.get("authority_profile"), str) else None
        self.authority_owner_kind: str | None = authority_state.get("authority_owner_kind") if isinstance(authority_state.get("authority_owner_kind"), str) else None
        self.semantic_owner_id: str | None = authority_state.get("semantic_owner_id") if isinstance(authority_state.get("semantic_owner_id"), str) else None
        self.operator_ai_id: str | None = authority_state.get("operator_ai_id") if isinstance(authority_state.get("operator_ai_id"), str) else None
        self.handoff_policy: str | None = authority_state.get("handoff_policy") if isinstance(authority_state.get("handoff_policy"), str) else None
        self.interrupt_policy: str | None = authority_state.get("interrupt_policy") if isinstance(authority_state.get("interrupt_policy"), str) else None
        self.owner_profile_id = authority_state.get("owner_profile_id") if isinstance(authority_state.get("owner_profile_id"), str) else self.owner_profile_id
        self.bound_ai_id = authority_state.get("bound_ai_id") if isinstance(authority_state.get("bound_ai_id"), str) else self.bound_ai_id
        authority_inputs_present = any(
            key in self.config
            for key in (
                "spatial_mode",
                "authority_profile",
                "authority_owner_kind",
                "semantic_owner_id",
                "owner_profile_id",
                "bound_ai_id",
                "bound_ai_instance_id",
                "canvas_node_id",
                "bind_mode",
                "canvas_scope_key",
                "canvas_target_ai_id",
                "current_user_id",
                "current_ai_id",
            )
        ) or self.owner_profile_id is not None or self.bound_ai_id is not None
        if authority_inputs_present:
            self.config.update(authority_state)

        self.created_at = datetime.now(UTC)
        self.updated_at = datetime.now(UTC)
        self.status = ViewportSessionStatus.PENDING
        self.state: dict[str, Any] = {}
        self._running = False
        self._error: str | None = None

    @property
    @abstractmethod
    def slot_type(self) -> str:
        """
        슬롯 타입 식별자.
        manifest.json의 slot_type과 일치해야 합니다.
        """
        pass

    @abstractmethod
    async def start(self) -> None:
        """
        세션 시작.
        필요한 리소스(Playwright, PTY 등)를 초기화합니다.
        """
        pass

    @abstractmethod
    async def stop(self) -> None:
        """
        세션 종료.
        모든 리소스를 정리합니다.
        """
        pass

    @abstractmethod
    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """
        SSE 스트림용 상태 업데이트 생성기.

        Yields:
            dict: {
                "type": "event_type",
                "data": {...},
                "timestamp": "ISO8601"
            }
        """
        pass

    @abstractmethod
    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """
        사용자/AI 액션 처리.

        Args:
            action: 액션 이름 (예: "navigate", "click", "type")
            params: 액션 파라미터

        Returns:
            dict: {"success": bool, ...결과 데이터}
        """
        pass

    def get_state_snapshot(self) -> dict[str, Any]:
        """
        현재 상태 스냅샷.
        프론트엔드 렌더링 및 세션 복원용.
        """
        return {
            "session_id": self.session_id,
            "slot_type": self.slot_type,
            "status": self.status.value,
            "user_id": str(self.user_id) if self.user_id else None,
            "owner_profile_id": self.owner_profile_id,
            "bound_ai_id": self.bound_ai_id,
            "browser_workspace_id": self.browser_workspace_id,
            "spatial_mode": self.spatial_mode,
            "authority_profile": self.authority_profile,
            "authority_owner_kind": self.authority_owner_kind,
            "semantic_owner_id": self.semantic_owner_id,
            "operator_ai_id": self.operator_ai_id,
            "handoff_policy": self.handoff_policy,
            "interrupt_policy": self.interrupt_policy,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "config": self.config,
            "state": self.state,
            "error": self._error,
        }

    async def pause(self) -> None:
        """세션 일시 정지 (선택적 구현)"""
        self.status = ViewportSessionStatus.PAUSED
        self._running = False

    async def resume(self) -> None:
        """세션 재개 (선택적 구현)"""
        self.status = ViewportSessionStatus.RUNNING
        self._running = True

    def set_error(self, error: str) -> None:
        """에러 상태 설정"""
        self._error = error
        self.status = ViewportSessionStatus.ERROR
        self._running = False

    def update_state(self, **kwargs) -> None:
        """상태 부분 업데이트"""
        self.state.update(kwargs)
        self.updated_at = datetime.now(UTC)

    # =========================================================================
    # Binding AI Integration (Optional Interface Domain; Layer outside core stack)
    # Reference: docs/BINDING_AI_ARCHITECTURE.md
    # =========================================================================

    def get_binding_context(self) -> dict[str, Any]:
        """
        현재 Viewport 상태를 Binding AI Context로 변환.

        하위 클래스에서 오버라이드하여 Viewport-specific 데이터를 추가해야 합니다.
        예: Browser는 DOM 스냅샷, File은 커서 위치 등.

        Returns:
            dict: BindingContext 생성에 필요한 데이터
                - viewport_id: 세션 ID
                - viewport_type: 슬롯 타입
                - session_id: 백엔드 세션 ID
                - user_id: 사용자 ID
                - state: 현재 상태
                - focus_element: (Optional) 포커스된 요소 정보
                - screenshot_base64: (Optional) 스크린샷
        """
        return {
            "viewport_id": self.session_id,
            "viewport_type": self.slot_type,
            "session_id": self.session_id,
            "user_id": str(self.user_id) if self.user_id else None,
            "state": self.state,
            "focus_element": None,  # 하위 클래스에서 오버라이드
            "screenshot_base64": None,  # 하위 클래스에서 오버라이드
        }

    def build_viewport_context(
        self,
        profile: str = "fill",
        budget: dict[str, Any] | None = None,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> ViewportContextEnvelope:
        """
        Canonical viewport-authored context builder (sync compat seam).

        Phase-1:
        - Existing slots may continue to own `get_binding_context()`.
        - This method wraps that legacy shape into `ViewportContextEnvelope` so
          downstream consumers can start converging on one authored contract.
        """
        binding_context = self.get_binding_context()
        return ViewportContextEnvelope.from_binding_context_dict(
            binding_context,
            profile=profile,
            budget=budget,
            attachments=attachments,
        )

    async def build_viewport_context_async(
        self,
        profile: str = "fill",
        budget: dict[str, Any] | None = None,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> ViewportContextEnvelope:
        """
        Async canonical viewport-authored context builder.

        Default behavior keeps compatibility with sync-only slots.
        Async-capable slots (e.g. terminal/browser) may override for richer
        runtime extraction without changing the downstream consumer contract.
        """
        return self.build_viewport_context(profile=profile, budget=budget, attachments=attachments)

    def apply_binding_output(self, payload: Any, payload_type: str = "text") -> bool:
        """
        Binding AI 결과를 Viewport에 적용.

        하위 클래스에서 오버라이드하여 실제 동작을 구현해야 합니다.
        예: Browser는 DOM 요소에 값 입력, File은 커서 위치에 텍스트 삽입 등.

        Args:
            payload: AI가 생성한 값 (str, dict, bytes 등)
            payload_type: 값 타입 ("text", "json", "code", "image_url" 등)

        Returns:
            bool: 적용 성공 여부
        """
        # 기본 구현: 상태에 기록만 (하위 클래스에서 오버라이드 필요)
        self.update_state(
            binding_applied=True,
            last_binding_payload=payload,
            last_binding_type=payload_type,
        )
        return True
