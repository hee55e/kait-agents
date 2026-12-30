from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.user import User
from kait_os_main.services.conversation.interaction import (
    ConversationContextMixin,
    ConversationOrchestrationMixin,
    ConversationOrchestrationTerminalMixin,
    ConversationPersistenceMixin,
    ConversationStreamMixin,
)
from kait_os_main.services.conversation.input_processor import InputProcessor
from kait_os_main.services.conversation.stream_handler import StreamHandler
from kait_os_main.utils.json_utils import clone_json_value


class ConversationService(
    ConversationStreamMixin,
    ConversationOrchestrationMixin,
    ConversationOrchestrationTerminalMixin,
    ConversationPersistenceMixin,
    ConversationContextMixin,
):
    """
    대화 서비스 퍼사드
    - 외부 진입 계약(stream_turn 및 주요 메서드 시그니처) 유지
    - 내부 구현은 책임별 mixin으로 분리
    """

    def __init__(
        self,
        db: AsyncSession | None,
        user: User,
        unit_of_work=None,
        messenger_delivery_contract: dict[str, Any] | None = None,
        owner_input_admission: dict[str, Any] | None = None,
        subagent_worker_runtime: dict[str, Any] | None = None,
        execution_config_overrides: dict[str, dict[str, Any]] | None = None,
    ):
        self.db = db
        if unit_of_work is None and db is None:
            from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

            unit_of_work = get_orchestration_dependencies().unit_of_work
        self.unit_of_work = unit_of_work
        self.user = user
        self._user_uuid = self._resolve_user_uuid(user)
        self._user_id = str(self._user_uuid) if self._user_uuid else None
        self._executor_config = None
        self._executor_config_loaded = False
        self._messenger_delivery_contract = (
            clone_json_value(messenger_delivery_contract)
            if isinstance(messenger_delivery_contract, dict)
            else None
        )
        self._owner_input_admission = (
            clone_json_value(owner_input_admission)
            if isinstance(owner_input_admission, dict)
            else None
        )
        # Server-owned subagent worker runtime (frozen contract + forked parent
        # snapshot). Restored by the execution runner from the durable row; the
        # request never supplies it.
        self._subagent_worker_runtime = (
            clone_json_value(subagent_worker_runtime)
            if isinstance(subagent_worker_runtime, dict)
            else None
        )
        # Server-owned per-execution processor config overrides (trigger preset).
        # Restored by the execution runner from the durable row; the request
        # never supplies it.
        self._execution_config_overrides = (
            clone_json_value(execution_config_overrides)
            if isinstance(execution_config_overrides, dict) and execution_config_overrides
            else None
        )
        self._finalized_owner_input_boundary: dict[str, Any] | None = None

        # 서비스 초기화
        self.input_processor = InputProcessor()
        self.stream_handler = StreamHandler()
        # DB-bound helpers are created inside the owning phase UoW. Keeping them
        # here would retain a closed session across provider/tool waits.

        # 선저장 사용자 메시지 추적 (start 단계 persistence)
        self._pending_user_message: dict[str, Any] | None = None
        # 점진적 영속성 추적
        self._current_assistant_message_id: UUID | None = None

        self._assistant_boundary_id: UUID | None = None
        self._assistant_durable_boundary_reset_applied: bool = False
        self._target_session_id: UUID | None = None
        self._current_execution_id: str | None = None
        self._current_turn_id: str | None = None
        self._preservation_receipts: dict[tuple[str, str], dict[str, Any]] = {}
        self._current_managed_restart_request: dict[str, Any] | None = None
        # terminal 저장 완료 후 cancel/error flush 재진입 방지 플래그
        self._terminal_persisted: bool = False

    def record_preservation_receipt(
        self,
        *,
        execution_id: Any,
        turn_id: Any,
        receipt: dict[str, Any],
    ) -> None:
        execution_key = str(execution_id or "").strip()
        turn_key = str(turn_id or "").strip()
        if not execution_key or not turn_key or not isinstance(receipt, dict):
            return
        self._preservation_receipts[(execution_key, turn_key)] = clone_json_value(receipt)

    def consume_preservation_receipt(
        self,
        *,
        execution_id: Any,
        turn_id: Any,
    ) -> dict[str, Any] | None:
        execution_key = str(execution_id or "").strip()
        turn_key = str(turn_id or "").strip()
        if not execution_key or not turn_key:
            return None
        receipt = self._preservation_receipts.pop((execution_key, turn_key), None)
        return clone_json_value(receipt) if isinstance(receipt, dict) else None

    def _require_unit_of_work(self):
        if self.unit_of_work is None:
            raise RuntimeError("ConversationService requires a phase-scoped unit_of_work when db is not bound")
        return self.unit_of_work
