"""
Recursion State Management

RecursionStatus: 재귀 상태 열거형
RecursionState: 재귀 실행 상태를 관리하는 클래스

분리 이유:
- Single Responsibility: 상태 관리 로직만 담당
- 테스트 용이성: 독립적 단위 테스트 가능
- 재사용성: 다른 모듈에서 상태만 필요할 때 경량 import
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)


class RecursionStatus(Enum):
    """재귀 상태 열거형"""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    MAX_ITERATIONS_REACHED = "max_iterations_reached"


@dataclass
class RecursionState:
    """
    재귀 실행의 상태를 관리하는 클래스

    이 클래스는 재귀 루프의 전체 생명주기를 추적하고 관리합니다.
    각 재귀 세션은 고유한 ID를 가지며, 상태 전환과 메트릭을 기록합니다.
    """

    # 식별자
    recursion_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str = ""
    processor_name: str = ""

    # 상태 정보
    status: RecursionStatus = RecursionStatus.NOT_STARTED
    current_iteration: int = 0  # 1-based iteration count (0 = not started)
    max_iterations: int = 0  # configured sentinel; loop runner resolves 0 to the runtime safety cap
    terminal_reason: str | None = None
    worker_wait_trusted_ack_evidence: dict[str, Any] | None = None

    # 시간 정보
    started_at: datetime | None = None
    completed_at: datetime | None = None
    last_update_at: datetime | None = None
    last_progress_at: datetime | None = None
    last_meaningful_change_at: datetime | None = None

    # 도구 실행 정보
    total_tool_calls: int = 0
    successful_tool_calls: int = 0
    failed_tool_calls: int = 0
    tool_call_history: list[dict[str, Any]] = field(default_factory=list)
    last_tool_name: str | None = None
    last_tool_call_signature: str | None = None
    last_non_retryable_failure_signature: str | None = None
    last_non_retryable_failure_count: int = 0
    last_non_retryable_failure_tool_name: str | None = None
    last_non_retryable_failure_error_code: str | None = None
    last_non_retryable_failure_message: str | None = None
    runtime_mounts: list[dict[str, Any]] = field(default_factory=list)

    # 메시지 추적
    message_count_start: int = 0
    message_count_current: int = 0

    # 성능 메트릭
    total_tokens_used: int = 0
    total_time_ms: int = 0

    # 에러 정보
    error_message: str | None = None
    last_error: dict[str, Any] | None = None

    # 대기/운영자 안전 정보
    awaiting_hitl: bool = False
    awaiting_client_tool_result: bool = False
    awaiting_input_injection: bool = False
    monitoring_risk_level: str | None = None

    def _touch(self, *, progress: bool = False, meaningful: bool = False) -> datetime:
        now = datetime.now()
        self.last_update_at = now
        if progress:
            self.last_progress_at = now
        if meaningful:
            self.last_meaningful_change_at = now
        return now

    def start(
        self, session_id: str, processor_name: str, initial_message_count: int, max_iterations: int | None = None
    ):
        """재귀 시작"""
        self.session_id = session_id
        self.processor_name = processor_name
        if max_iterations is not None:
            self.max_iterations = max_iterations
        self.status = RecursionStatus.IN_PROGRESS
        self.terminal_reason = None
        self.worker_wait_trusted_ack_evidence = None
        self.awaiting_hitl = False
        self.awaiting_client_tool_result = False
        self.awaiting_input_injection = False
        self.monitoring_risk_level = None
        self.last_non_retryable_failure_signature = None
        self.last_non_retryable_failure_count = 0
        self.last_non_retryable_failure_tool_name = None
        self.last_non_retryable_failure_error_code = None
        self.last_non_retryable_failure_message = None
        self.started_at = datetime.now()
        self.last_update_at = self.started_at
        self.last_progress_at = self.started_at
        self.last_meaningful_change_at = self.started_at
        self.message_count_start = initial_message_count
        self.message_count_current = initial_message_count
        logger.debug(
            "[RecursionState] Started recursion %s for %s",
            mask_identifier(self.recursion_id),
            processor_name,
        )

    def update_iteration(self, iteration: int):
        """반복 횟수 업데이트"""
        # iteration은 0-based index, current_iteration은 1-based count로 유지
        self.current_iteration = iteration + 1
        self._touch(progress=True)

        # Raw configured limit bookkeeping; the loop runner enforces the effective safety cap.
        # ⚠️ FIX: >= 대신 > 사용
        # max_iterations=1이면 첫 번째 iteration(1)은 정상 실행되고,
        # 두 번째 iteration(2)이 시작될 때 MAX_ITERATIONS_REACHED가 됨
        # 이렇게 해야 첫 번째 LLM 호출에서 tool_calls가 없을 때 정상 종료됨
        if self.max_iterations > 0 and self.current_iteration > self.max_iterations:
            self.mark_max_iterations_reached()
            logger.warning(
                f"[RecursionState] Max iterations reached: {self.current_iteration}/{self.max_iterations}"
            )

    def add_tool_call(self, tool_name: str, args: dict, success: bool, result_summary: str | None = None):
        """도구 호출 기록 (자동 트리밍 포함)"""
        self.total_tool_calls += 1
        if success:
            self.successful_tool_calls += 1
        else:
            self.failed_tool_calls += 1

        tool_record = {
            "tool_name": tool_name,
            "args": args,
            "iteration": self.current_iteration,
            "success": success,
            "result_summary": result_summary,
            "timestamp": datetime.now().isoformat(),
        }
        self.tool_call_history.append(tool_record)
        # Invocation settlement proves activity, not advancement of the Owner's outcome.
        self.note_tool_call(tool_name, args, meaningful=False)

        logger.debug(f"[RecursionState] Tool call recorded: {tool_name} (success={success})")

        # 메모리 누수 방지: 최대 100개 도구 호출 기록 유지
        # 히스토리 캡은 기본 반복 설정과 무관하게 메모리 상한을 유지한다.
        # 정상적인 상한 유지 경로이므로 problem-trace WARNING으로 승격하지 않는다.
        if len(self.tool_call_history) > 100:
            logger.debug(
                "[RecursionState] Tool call history cap exceeded (%s entries); trimming oldest 20 entries",
                len(self.tool_call_history),
            )
            self.tool_call_history = self.tool_call_history[-80:]

    @staticmethod
    def build_tool_call_signature(tool_name: str, args: Any) -> str:
        """도구 이름/인자를 기반으로 마지막 호출 식별 시그니처를 생성한다."""
        import json

        try:
            normalized_args = args if isinstance(args, (dict, list, str, int, float, bool)) or args is None else str(args)
            return json.dumps({"tool": tool_name or "unknown", "args": normalized_args}, sort_keys=True, ensure_ascii=False)
        except Exception:
            return f"{tool_name or 'unknown'}:{str(args)[:200]}"

    def note_tool_call(
        self,
        tool_name: str | None,
        args: Any,
        *,
        signature: str | None = None,
        meaningful: bool = False,
    ) -> str:
        """가장 최근 도구 호출 정보를 SSOT 상태에 반영한다."""
        normalized_tool_name = str(tool_name or "unknown")
        resolved_signature = signature or self.build_tool_call_signature(normalized_tool_name, args)
        self.last_tool_name = normalized_tool_name
        self.last_tool_call_signature = resolved_signature
        self._touch(progress=True, meaningful=meaningful)
        return resolved_signature

    def note_non_retryable_failure(
        self,
        *,
        signature: str,
        tool_name: str,
        error_code: str | None,
        error_message: str | None,
    ) -> int:
        """Track consecutive identical non-retryable failures for recursion policy."""
        normalized_signature = str(signature or "").strip()
        if not normalized_signature:
            return 0
        if self.last_non_retryable_failure_signature == normalized_signature:
            self.last_non_retryable_failure_count += 1
        else:
            self.last_non_retryable_failure_count = 1
        self.last_non_retryable_failure_signature = normalized_signature
        self.last_non_retryable_failure_tool_name = str(tool_name or "unknown")
        self.last_non_retryable_failure_error_code = str(error_code or "").strip() or None
        self.last_non_retryable_failure_message = str(error_message or "").strip() or None
        self._touch(progress=True, meaningful=True)
        return self.last_non_retryable_failure_count

    def reset_non_retryable_failure_streak(self) -> None:
        """Reset only the active consecutive-failure streak."""
        if self.last_non_retryable_failure_signature is None and self.last_non_retryable_failure_count == 0:
            return
        self.last_non_retryable_failure_signature = None
        self.last_non_retryable_failure_count = 0
        self.last_non_retryable_failure_tool_name = None
        self.last_non_retryable_failure_error_code = None
        self.last_non_retryable_failure_message = None
        self._touch(progress=True, meaningful=True)

    def merge_runtime_mounts(self, mounts: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """Merge request/session runtime mounts into recursion-owned live state."""
        if not isinstance(mounts, list) or not mounts:
            return list(self.runtime_mounts or [])
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in list(self.runtime_mounts or []) + list(mounts):
            if not isinstance(item, dict):
                continue
            alias = str(item.get("alias") or "").strip()
            if not alias or alias in seen:
                continue
            seen.add(alias)
            merged.append(dict(item))
        self.runtime_mounts = merged
        self._touch(progress=True, meaningful=True)
        return list(self.runtime_mounts)

    def update_message_count(self, count: int):
        """메시지 카운트 업데이트"""
        self.message_count_current = count
        self._touch()

    def add_tokens(self, tokens: int):
        """토큰 사용량 추가"""
        self.total_tokens_used += tokens
        self._touch()

    def set_terminal_reason(self, reason: str | None, *, overwrite: bool = True):
        """운영자 관점의 terminal reason을 설정한다."""
        if not reason:
            return
        if self.terminal_reason and not overwrite:
            return
        if self.terminal_reason == reason:
            return
        self.terminal_reason = reason
        self._touch(progress=True, meaningful=True)

    def set_waiting_hitl(self, is_waiting: bool, *, risk_level: str | None = None):
        """HITL 대기 상태를 설정한다."""
        normalized = bool(is_waiting)
        if self.awaiting_hitl == normalized and (normalized is False or risk_level == self.monitoring_risk_level):
            return
        self.awaiting_hitl = normalized
        self.monitoring_risk_level = risk_level if normalized and risk_level else None
        self._touch(progress=True, meaningful=True)

    def set_waiting_client_tool_result(self, is_waiting: bool):
        """클라이언트 도구 결과 대기 상태를 설정한다."""
        normalized = bool(is_waiting)
        if self.awaiting_client_tool_result == normalized:
            return
        self.awaiting_client_tool_result = normalized
        self._touch(progress=True, meaningful=True)

    def set_waiting_input_injection(self, is_waiting: bool):
        """입력 주입 handoff 대기 상태를 설정한다."""
        normalized = bool(is_waiting)
        if self.awaiting_input_injection == normalized:
            return
        self.awaiting_input_injection = normalized
        self._touch(progress=True, meaningful=True)

    def mark_max_iterations_reached(self):
        """최대 반복 도달 상태를 명시적으로 기록한다."""
        self.status = RecursionStatus.MAX_ITERATIONS_REACHED
        self.set_terminal_reason(RuntimeTransitionReason.MAX_ITERATIONS_REACHED.value, overwrite=False)
        self._touch(progress=True, meaningful=True)

    def complete(self, final_output: str = ""):
        """재귀 완료"""
        if self.status == RecursionStatus.COMPLETED:
            return

        # 실패/최대 반복 상태는 유지하되 시간 메트릭만 기록
        if self.status in (RecursionStatus.FAILED, RecursionStatus.INTERRUPTED, RecursionStatus.MAX_ITERATIONS_REACHED):
            self.awaiting_hitl = False
            self.awaiting_client_tool_result = False
            self.awaiting_input_injection = False
            if not self.completed_at:
                self.completed_at = datetime.now()
            if self.started_at:
                self.total_time_ms = int((self.completed_at - self.started_at).total_seconds() * 1000)
            self._touch()
            return

        self.status = RecursionStatus.COMPLETED
        self.awaiting_hitl = False
        self.awaiting_client_tool_result = False
        self.awaiting_input_injection = False
        if not self.terminal_reason:
            self.terminal_reason = RuntimeTransitionReason.COMPLETED.value
        self.completed_at = datetime.now()

        if self.started_at:
            self.total_time_ms = int((self.completed_at - self.started_at).total_seconds() * 1000)

        self._touch(progress=True)
        logger.info(
            "[RecursionState] Completed recursion=%s iterations=%s tool_calls=%s success=%s failed=%s time_ms=%s tokens=%s",
            mask_identifier(self.recursion_id),
            self.current_iteration,
            self.total_tool_calls,
            self.successful_tool_calls,
            self.failed_tool_calls,
            self.total_time_ms,
            self.total_tokens_used,
        )

    def interrupt(self, reason: str) -> None:
        # The execution owner settles stop provenance and verifies preservation.
        self.status = RecursionStatus.INTERRUPTED
        self.awaiting_hitl = False
        self.awaiting_client_tool_result = False
        self.awaiting_input_injection = False
        self.completed_at = datetime.now()
        if self.started_at:
            self.total_time_ms = int((self.completed_at - self.started_at).total_seconds() * 1000)
        self.set_terminal_reason(reason)
        self._touch(progress=True, meaningful=True)
    def fail(self, error_message: str, error_details: dict[str, Any] | None = None):
        """재귀 실패"""
        self.status = RecursionStatus.FAILED
        self.awaiting_hitl = False
        self.awaiting_client_tool_result = False
        self.awaiting_input_injection = False
        self.completed_at = datetime.now()
        self.error_message = error_message
        self.set_terminal_reason(RuntimeTransitionReason.FAILED.value, overwrite=False)

        if error_details:
            self.last_error = error_details

        if self.started_at:
            self.total_time_ms = int((self.completed_at - self.started_at).total_seconds() * 1000)

        self._touch(progress=True, meaningful=True)
        logger.error(f"[RecursionState] Failed recursion {self.recursion_id}: {error_message}")

    def _derive_semantic_progress_state(self) -> str:
        if self.awaiting_hitl:
            return "waiting_hitl"
        if self.awaiting_client_tool_result:
            return "waiting_client_tool_result"
        if self.awaiting_input_injection:
            return "waiting_input_injection"

        if self.terminal_reason == RuntimeTransitionReason.YIELD_WAITING_FOR_WORKER.value:
            return "waiting_worker_result"
        if self.status == RecursionStatus.INTERRUPTED:
            return "interrupted"
        if self.status == RecursionStatus.FAILED or self.terminal_reason in {
            "failed",
            RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED.value,
            RuntimeTransitionReason.REPEATED_NON_RETRYABLE_TOOL_FAILURE.value,
        }:
            return "failed"
        if self.status == RecursionStatus.COMPLETED:
            return "completed"
        if self.terminal_reason == "max_iterations_reached":
            return "repeating"
        if self.status == RecursionStatus.MAX_ITERATIONS_REACHED or self.terminal_reason in {
            "converged",
            "break_recursion_requested",
            "background_tool_handoff",
            "input_injection_intercepted",
            "delegate_routed",
            "hitl_rejected",
            "hitl_timeout",
            "completed",
        }:
            return "completed"
        if self.current_iteration > 0 or self.total_tool_calls > 0:
            return "activity_only"
        return "idle"

    def _derive_risk_level(self) -> str:
        if self.monitoring_risk_level:
            return self.monitoring_risk_level
        if self.awaiting_hitl or self.status == RecursionStatus.FAILED or self.terminal_reason in {
            "failed",
            RuntimeTransitionReason.REPEATED_NON_RETRYABLE_TOOL_FAILURE.value,
        }:
            return "high"
        if self.awaiting_client_tool_result or self.awaiting_input_injection:
            return "moderate"
        if self.terminal_reason in {"max_iterations_reached", "hitl_timeout"}:
            return "moderate"
        return "low"

    def _derive_stop_safety(self) -> str:
        if self.awaiting_hitl or self.awaiting_client_tool_result:
            return "do_not_stop"
        if self.awaiting_input_injection:
            return "safe_to_stop"
        if self.status in (
            RecursionStatus.COMPLETED, RecursionStatus.FAILED,
            RecursionStatus.INTERRUPTED, RecursionStatus.MAX_ITERATIONS_REACHED,
        ):
            return "safe_to_stop"
        if self.terminal_reason in {
            "converged",
            "break_recursion_requested",
            "background_tool_handoff",
            "input_injection_intercepted",
            "max_iterations_reached",
            "delegate_routed",
            "hitl_rejected",
            "hitl_timeout",
            "completed",
            "failed",
        }:
            return "safe_to_stop"
        return "stop_with_caution"

    def _derive_stop_reason_hint(self) -> str | None:
        if self.awaiting_hitl:
            return "Human approval is currently pending."
        if self.awaiting_client_tool_result:
            return "Client-side tool execution is still waiting for a result."
        if self.awaiting_input_injection:
            return "A queued user input has been intercepted and will continue on the next turn."

        if self.terminal_reason == RuntimeTransitionReason.YIELD_WAITING_FOR_WORKER.value:
            return "The current Parent execution yielded because a registered worker continuation will resume dependent judgment."
        if self.terminal_reason == "converged":
            return "The loop ended because the assistant produced a plain response without more tool calls."
        if self.terminal_reason == "break_recursion_requested":
            return "All tool results explicitly requested break_recursion=true."
        if self.terminal_reason == "background_tool_handoff":
            return "A tool returned a background handoff result and can be polled without another LLM continuation."
        if self.terminal_reason == "input_injection_intercepted":
            return "A queued input injection interrupted the current recursion turn."
        if self.terminal_reason == "max_iterations_reached":
            return "The configured recursion iteration limit was reached."
        if self.status == RecursionStatus.FAILED or self.terminal_reason == "failed":
            return self.error_message or "The recursion loop terminated due to an error."
        if self.terminal_reason == "hitl_rejected":
            return "The human-in-the-loop review rejected the pending tool action."
        if self.terminal_reason == "hitl_timeout":
            return "The human-in-the-loop review timed out before approval was received."
        if self.terminal_reason == "delegate_routed":
            return "The loop handed execution off to an internal delegate route."
        if self.terminal_reason == "completed":
            return "The recursion loop completed."
        return None

    def to_dict(self) -> dict[str, Any]:
        """상태를 딕셔너리로 변환"""
        semantic_progress_state = self._derive_semantic_progress_state()
        risk_level = self._derive_risk_level()
        stop_safety = self._derive_stop_safety()
        stop_reason_hint = self._derive_stop_reason_hint()
        return {
            "recursion_id": self.recursion_id,
            "session_id": self.session_id,
            "processor_name": self.processor_name,
            "status": self.status.value,
            "current_iteration": self.current_iteration,
            "max_iterations": self.max_iterations,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "last_update_at": self.last_update_at.isoformat() if self.last_update_at else None,
            "last_progress_at": self.last_progress_at.isoformat() if self.last_progress_at else None,
            "last_meaningful_change_at": self.last_meaningful_change_at.isoformat() if self.last_meaningful_change_at else None,
            "total_tool_calls": self.total_tool_calls,
            "successful_tool_calls": self.successful_tool_calls,
            "failed_tool_calls": self.failed_tool_calls,
            "message_count_start": self.message_count_start,
            "message_count_current": self.message_count_current,
            "total_tokens_used": self.total_tokens_used,
            "total_time_ms": self.total_time_ms,
            "error_message": self.error_message,
            "terminal_reason": self.terminal_reason,
            "worker_wait_trusted_ack_evidence": (
                clone_json_value(self.worker_wait_trusted_ack_evidence)
                if isinstance(self.worker_wait_trusted_ack_evidence, dict)
                else None
            ),
            "semantic_progress_state": semantic_progress_state,
            # Runtime lifecycle and tool success are not outcome acceptance evidence.
            "outcome_progress": "unverified",
            "risk_level": risk_level,
            "stop_safety": stop_safety,
            "stop_reason_hint": stop_reason_hint,
            "last_tool_name": self.last_tool_name,
            "last_tool_call_signature": self.last_tool_call_signature,
            "last_non_retryable_failure_signature": self.last_non_retryable_failure_signature,
            "last_non_retryable_failure_count": self.last_non_retryable_failure_count,
            "last_non_retryable_failure_tool_name": self.last_non_retryable_failure_tool_name,
            "last_non_retryable_failure_error_code": self.last_non_retryable_failure_error_code,
            "last_non_retryable_failure_message": self.last_non_retryable_failure_message,
            "awaiting_hitl": self.awaiting_hitl,
            "awaiting_client_tool_result": self.awaiting_client_tool_result,
            "awaiting_input_injection": self.awaiting_input_injection,
        }

    def build_monitoring_summary(self, reason: str = "snapshot") -> dict[str, Any]:
        """로그/관측용 축약 요약을 생성한다. 항상 to_dict()를 SSOT로 사용한다."""
        payload = self.to_dict()
        signature = payload.get("last_tool_call_signature")
        return {
            "reason": reason,
            "recursion_id": payload.get("recursion_id"),
            "status": payload.get("status"),
            "current_iteration": payload.get("current_iteration"),
            "max_iterations": payload.get("max_iterations"),
            "terminal_reason": payload.get("terminal_reason"),
            "semantic_progress_state": payload.get("semantic_progress_state"),
            "outcome_progress": payload.get("outcome_progress"),
            "risk_level": payload.get("risk_level"),
            "stop_safety": payload.get("stop_safety"),
            "awaiting_hitl": payload.get("awaiting_hitl"),
            "awaiting_client_tool_result": payload.get("awaiting_client_tool_result"),
            "awaiting_input_injection": payload.get("awaiting_input_injection"),
            "last_tool_name": payload.get("last_tool_name"),
            # Keep exact call identity in runtime/journal, never repeat raw arguments in logs.
            "last_tool_call_signature_sha256": (
                hashlib.sha256(signature.encode("utf-8")).hexdigest() if isinstance(signature, str) else None
            ),
            "last_tool_call_signature_chars": len(signature) if isinstance(signature, str) else 0,
            "last_non_retryable_failure_count": payload.get("last_non_retryable_failure_count"),
            "last_non_retryable_failure_error_code": payload.get("last_non_retryable_failure_error_code"),
        }

    def log_monitoring_summary(self, reason: str = "snapshot") -> None:
        """구조화된 recursion monitoring 요약 로그를 남긴다."""
        logger.debug("[RecursionMonitor] %s", safe_json_dumps(self.build_monitoring_summary(reason)))

    def get_progress_message(self) -> str:
        """진행 상태 메시지 생성"""
        if self.status == RecursionStatus.NOT_STARTED:
            return "재귀 시작 대기 중"
        elif self.status == RecursionStatus.IN_PROGRESS:
            max_display = "∞" if self.max_iterations == 0 else str(self.max_iterations)
            return f"🔄 반복 {self.current_iteration}/{max_display} | 도구 호출 {self.total_tool_calls}회"
        elif self.status == RecursionStatus.COMPLETED:
            return f"✅ 완료: {self.current_iteration}회 반복, {self.total_tool_calls}개 도구 호출"
        elif self.status == RecursionStatus.MAX_ITERATIONS_REACHED:
            return f"⚠️ 최대 반복 도달: {self.current_iteration}/{self.max_iterations}"
        elif self.status == RecursionStatus.INTERRUPTED:
            return "재귀 중단"
        elif self.status == RecursionStatus.FAILED:
            return f"❌ 재귀 실패: {self.error_message}"
        return "상태 불명"
