"""
CheckpointManager - 체크포인트/인터럽트 상태 관리

GraphExecutor에서 분리된 책임:
1. 체크포인트 저장/로드
2. 체크포인트 재개 로직
3. 인터럽트 상태 추출

이 모듈은 GraphExecutor의 책임 분리 리팩토링의 일환입니다.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast
from uuid import UUID, uuid4

from kait_os_main.core.common.enums import CheckpointType
from kait_os_main.core.common.interrupts import InterruptInfo, apply_interrupt_defaults
from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES
from kait_os_main.core.execution.external_input_boundary import (
    EXTERNAL_INPUT_SEEN_KEY,
    external_input_seen,
    seed_resumed_run_cache_external_input_seen,
)

from ..execution_context import ExecutionContext
from .context_keys import (
    HITL_RESUME_KEY_PREFIX,
    PERSISTABLE_INTERNAL_KEYS,
    PIPELINE_RUN_CACHE,
)

logger = logging.getLogger(__name__)


class CheckpointPersistenceError(RuntimeError):
    """Raised when a resumable checkpoint cannot be persisted."""


class CheckpointManager:
    """
    체크포인트 저장, 로드, 재개를 담당하는 클래스.

    GraphExecutor에서 분리되어 체크포인트 관련 로직을 캡슐화합니다.
    """

    def __init__(self, checkpoint_store, db=None):
        """
        Args:
            checkpoint_store: 체크포인트 저장소 (save/load/delete 인터페이스)
            db: 데이터베이스 세션 (ExecutionState 영속화용)
        """
        self._checkpoint_store = checkpoint_store
        self.db = db

    @property
    def is_enabled(self) -> bool:
        """체크포인트 기능 활성화 여부"""
        return self._checkpoint_store is not None

    async def _store_save(
        self,
        checkpoint_id: str,
        session_id: str | None,
        ai_instance_id: str | None,
        state: dict[str, Any],
        *,
        user_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        save_fn = cast(
            Callable[..., Awaitable[None]],
            self._checkpoint_store.save,
        )
        kwargs: dict[str, Any] = {
            "user_id": user_id,
            "metadata": metadata,
        }
        await save_fn(
            checkpoint_id,
            session_id,
            ai_instance_id,
            state,
            **kwargs,
        )

    async def _store_load(self, checkpoint_id: str) -> dict[str, Any] | None:
        load_fn = cast(
            Callable[[str], Awaitable[dict[str, Any] | None]],
            self._checkpoint_store.load,
        )
        return await load_fn(checkpoint_id)

    async def _store_delete(self, checkpoint_id: str) -> bool:
        delete_fn = cast(
            Callable[[str], Awaitable[bool]],
            self._checkpoint_store.delete,
        )
        return await delete_fn(checkpoint_id)

    @staticmethod
    def build_state(
        ctx: ExecutionContext,
        checkpoint_type: str = CheckpointType.AUTO.value,
        interrupt_info: InterruptInfo | None = None,
    ) -> dict[str, Any]:
        """Build the canonical checkpoint payload without performing storage I/O."""

        cache_dict_fn = getattr(ctx, "cache_dict", None)
        if callable(cache_dict_fn):
            cache_source = cache_dict_fn()
        else:
            cache_source = getattr(ctx, "run_cache", {})
        if not isinstance(cache_source, dict):
            cache_source = {}

        persisted_run_cache = {
            k: v
            for k, v in cache_source.items()
            if not k.startswith("_")
            or k in PERSISTABLE_INTERNAL_KEYS
            or k.startswith(HITL_RESUME_KEY_PREFIX)
        }
        # Always record the external-input boundary as an explicit JSON bool, so
        # a checkpoint written by this code is trustworthy evidence on resume.
        # Only checkpoints predating this marker lack the key.
        persisted_run_cache[EXTERNAL_INPUT_SEEN_KEY] = external_input_seen(cache_source)

        state: dict[str, Any] = {
            "checkpoint_type": checkpoint_type,
            "current_node_id": ctx.current_node_id,
            "current_step": ctx.current_step,
            "total_steps": ctx.total_steps,
            "current_input": ctx.current_input,
            "initial_input": ctx.initial_input,
            "input_type": ctx.input_type,
            "accumulated_logs": ctx.accumulated_logs,
            "executed_processors": ctx.executed_processors,
            PIPELINE_RUN_CACHE: persisted_run_cache,
        }
        if interrupt_info:
            state["interrupt_info"] = interrupt_info
        return state

    async def save(
        self,
        ctx: ExecutionContext,
        checkpoint_type: str = CheckpointType.AUTO.value,
        interrupt_info: InterruptInfo | None = None,
    ) -> str | None:
        """
        체크포인트 저장

        Args:
            ctx: 실행 컨텍스트
            checkpoint_type: 체크포인트 타입 (auto, interrupt, manual)
            interrupt_info: 인터럽트 정보 (interrupt 타입인 경우)

        Returns:
            생성된 체크포인트 ID 또는 None
        """
        if not self._checkpoint_store:
            return None

        checkpoint_id = f"cp_{uuid4().hex[:12]}"

        state = self.build_state(ctx, checkpoint_type, interrupt_info)

        try:
            await self._store_save(
                checkpoint_id=checkpoint_id,
                session_id=ctx.session_id,
                ai_instance_id=str(ctx.ai_instance_id),
                state=state,
                user_id=str(ctx.user_id) if ctx.user_id is not None else None,
            )
        except Exception as exc:
            logger.exception(
                "[CheckpointManager] Failed to persist checkpoint %s (type=%s)",
                checkpoint_id,
                checkpoint_type,
            )
            raise CheckpointPersistenceError(
                f"Failed to persist resumable checkpoint {checkpoint_id}"
            ) from exc

        logger.info(
            "[CheckpointManager] Checkpoint saved: %s (type=%s)",
            checkpoint_id,
            checkpoint_type,
        )
        return checkpoint_id

    @staticmethod
    def _state_run_cache(state: dict[str, Any]) -> dict[str, Any]:
        """Get the checkpoint run_cache bucket."""
        if not isinstance(state, dict):
            return {}
        run_cache = state.get(PIPELINE_RUN_CACHE)
        if isinstance(run_cache, dict):
            return run_cache
        return {}

    async def load(self, checkpoint_id: str) -> dict[str, Any] | None:
        """
        체크포인트 로드

        Args:
            checkpoint_id: 체크포인트 ID

        Returns:
            저장된 상태 또는 None
        """
        if not self._checkpoint_store:
            logger.warning("[CheckpointManager] No checkpoint store configured")
            return None

        return await self._store_load(checkpoint_id)

    async def delete(self, checkpoint_id: str) -> bool:
        """
        체크포인트 삭제

        Args:
            checkpoint_id: 체크포인트 ID

        Returns:
            삭제 성공 여부
        """
        if not self._checkpoint_store:
            return False

        try:
            return await self._store_delete(checkpoint_id)
        except Exception as e:
            logger.warning(f"[CheckpointManager] Failed to delete checkpoint {checkpoint_id}: {e}")
            return False

    def prepare_resume_state(
        self,
        checkpoint_state: dict[str, Any],
        user_decision: str,
        modified_input: Any | None = None,
    ) -> tuple[str | None, dict[str, Any], str | None]:
        """
        체크포인트 재개를 위한 상태 준비

        Args:
            checkpoint_state: 로드된 체크포인트 상태
            user_decision: 사용자 결정 (approve, reject, modify)
            modified_input: 수정된 입력 (modify인 경우)

        Returns:
            (next_node_id, state, error_message) 튜플
            error_message가 None이 아니면 처리 불가
        """
        state = checkpoint_state.get("state") if isinstance(checkpoint_state, dict) else None
        if not isinstance(state, dict):
            state = checkpoint_state

        interrupt_info = state.get("interrupt_info", {}) if isinstance(state, dict) else {}
        # Validate current_node_id from state (avoid __INTERRUPT__)
        from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

        cached_node_id = state.get("current_node_id")
        if cached_node_id == INTERRUPT_SIGNAL:
            cached_node_id = None

        apply_interrupt_defaults(
            interrupt_info,
            continue_node_id=cached_node_id,
            source_node_id=cached_node_id,
        )

        next_node_id = None
        error_message = None

        if user_decision == "reject":
            next_node_id = interrupt_info.get("reject_node_id")
            if not next_node_id:
                # Fallback to source node if it can handle rejection?
                # Usually rejection means 'stop' or 'go to error handler'.
                # If no handler, we error.
                error_message = "rejection_no_node"
        elif user_decision == "modify":
            next_node_id = interrupt_info.get("continue_node_id")
            if not next_node_id:
                next_node_id = interrupt_info.get("node_id")

            if modified_input is not None and isinstance(state, dict):
                state["current_input"] = modified_input
        else:  # approve
            next_node_id = interrupt_info.get("continue_node_id")
            if not next_node_id:
                next_node_id = interrupt_info.get("node_id")

            if isinstance(state, dict):
                self._apply_approval_fingerprint(state, interrupt_info)

        # Safety Check: Never resume from __INTERRUPT__ (infinite loop risk)
        if next_node_id == INTERRUPT_SIGNAL:
            logger.warning("[CheckpointManager] Resume target was __INTERRUPT__; falling back to source node")
            next_node_id = interrupt_info.get("node_id")

        if not next_node_id and not error_message:
            # Fallback to source node ID if everything else failed
            next_node_id = interrupt_info.get("node_id")
            if not next_node_id or next_node_id == INTERRUPT_SIGNAL:
                error_message = "no_continue_node"

        # Inject resume flag if we are returning to the same HITL node
        if next_node_id and next_node_id == interrupt_info.get("node_id"):
            if isinstance(state, dict):
                rc = self._state_run_cache(state)
                rc[f"{HITL_RESUME_KEY_PREFIX}{next_node_id}"] = {
                    "decision": user_decision,
                    "modified_input": modified_input,
                }

        return next_node_id, state, error_message

    def _apply_approval_fingerprint(
        self,
        state: dict[str, Any],
        interrupt_info: dict[str, Any],
    ) -> None:
        """승인된 도구 액션 핑거프린트를 상태에 추가"""
        tool_name = interrupt_info.get("tool_name")
        skeleton_args = interrupt_info.get("skeleton_args")

        if not (tool_name and skeleton_args is not None):
            return

        try:
            from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

            fingerprint = ApprovalPolicyService()._fingerprint_tool_action(tool_name, skeleton_args)

            run_cache = self._state_run_cache(state)
            approved_actions = run_cache.get(APPROVED_ACTIONS)
            if not approved_actions:
                run_cache[APPROVED_ACTIONS] = [fingerprint]
            elif fingerprint not in approved_actions:
                approved_actions.append(fingerprint)

            approved_tool_names = run_cache.get(APPROVED_TOOL_NAMES)
            if not approved_tool_names:
                run_cache[APPROVED_TOOL_NAMES] = [tool_name]
            elif tool_name not in approved_tool_names:
                approved_tool_names.append(tool_name)
        except Exception as exc:
            logger.debug("Failed to store approved action: %s", exc)

    def build_resume_params(
        self,
        checkpoint_state: dict[str, Any],
        state: dict[str, Any],
        next_node_id: str,
    ) -> dict[str, Any]:
        """
        execute_graph 호출을 위한 파라미터 구성

        Args:
            checkpoint_state: 원본 체크포인트 상태
            state: 처리된 상태
            next_node_id: 재개할 노드 ID

        Returns:
            execute_graph에 전달할 파라미터 딕셔너리
        """
        run_cache = self._state_run_cache(state) if isinstance(state, dict) else {}
        if isinstance(state, dict) and not isinstance(state.get(PIPELINE_RUN_CACHE), dict):
            # Keep the cache we are about to seed attached to the resumed state.
            state[PIPELINE_RUN_CACHE] = run_cache
        # An explicit recorded value is trusted as-is; a checkpoint that predates
        # the marker leaves the run's observations unknown, so resume keeps the
        # restriction rather than silently clearing it.
        seed_resumed_run_cache_external_input_seen(run_cache)
        return {
            "initial_input": state.get("current_input", "") if isinstance(state, dict) else "",
            "session_id": checkpoint_state.get("session_id", str(uuid4())),
            "ai_instance_id": UUID(checkpoint_state.get("ai_instance_id"))
            if checkpoint_state.get("ai_instance_id")
            else uuid4(),
            "input_type": state.get("input_type", "text") if isinstance(state, dict) else "text",
            "attachments": None,
            PIPELINE_RUN_CACHE: run_cache,
            "start_node_id": next_node_id,
            "user_id": checkpoint_state.get("user_id"),
        }
