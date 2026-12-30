"""Result-contract and filesystem failure handling mixin for tool executor."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.payload_text import coerce_payload_text
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value

logger = logging.getLogger(__name__)


_FAILURE_RESULT_STATUSES = frozenset({"error", "failed", "failure", "cancelled", "canceled", "not_found", "denied"})
_TIMEOUT_RESULT_STATUSES = frozenset({"timeout", "timed_out"})
_PENDING_APPROVAL_STATUSES = frozenset({"pending_approval", "approval_required", "awaiting_approval"})
_NON_TERMINAL_RESULT_STATUSES = frozenset({"running", "pending", "queued", "started", "in_progress"})
_TRUE_TEXT_VALUES = frozenset({"1", "true", "yes", "y", "on", "error", "err"})
_FALSE_TEXT_VALUES = frozenset({"0", "false", "no", "n", "off", "ok", "success"})
_COMMAND_RESULT_SHAPE_KEYS = frozenset(
    {
        "command",
        "command_id",
        "command_success",
        "stdout",
        "stderr",
        "stdout_tail",
        "stderr_tail",
        "exit_code",
        "process_exit_code",
        "process_error",
        "return_code_interpretation",
        "semantic_exit",
        "action_success",
        "action_outcome",
        "process_outcome",
    }
)
_NESTED_RESULT_KEYS = ("data", "result", "payload", "output", "content")


def _coerce_optional_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_TEXT_VALUES:
            return True
        if normalized in _FALSE_TEXT_VALUES:
            return False
    return None


def _coerce_optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        normalized = value.strip()
        if normalized:
            try:
                return int(normalized)
            except ValueError:
                return None
    return None


def _status(value: Mapping[str, object]) -> str:
    return str(value.get("status") or "").strip().lower()


def _has_error_value(value: object) -> bool:
    if value in (None, "", False):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return any(item not in (None, "", False, [], {}) for item in value.values())
    if isinstance(value, list):
        return any(item not in (None, "", False, [], {}) for item in value)
    return True


def _is_interrupted_result(value: Mapping[str, object]) -> bool:
    if value.get("interrupted") is True or _status(value) == "interrupted":
        return True
    return bool(str(value.get("interrupted_reason") or "").strip())


def _has_command_result_shape(value: Mapping[str, object]) -> bool:
    return any(key in value for key in _COMMAND_RESULT_SHAPE_KEYS)


def _is_successful_control_action_with_process_exit(value: Mapping[str, object]) -> bool:
    action_success = _coerce_optional_bool(value.get("action_success"))
    action_outcome = value.get("action_outcome")
    if action_success is not True and isinstance(action_outcome, Mapping):
        action_success = _coerce_optional_bool(action_outcome.get("success"))
    if action_success is not True:
        return False

    status = _status(value)
    exit_reason = str(value.get("exit_reason") or "").strip().lower()
    process_outcome = value.get("process_outcome")
    if isinstance(process_outcome, Mapping):
        exit_reason = exit_reason or str(process_outcome.get("exit_reason") or "").strip().lower()
        status = status or str(process_outcome.get("status") or "").strip().lower()

    if exit_reason == "user_terminate" or value.get("terminated") is True or status == "terminated":
        return True
    action_outcome_status = ""
    action_outcome_message = ""
    if isinstance(action_outcome, Mapping):
        action_outcome_status = str(action_outcome.get("status") or "").strip().lower()
        action_outcome_message = str(action_outcome.get("message") or "").strip().lower()
    message = str(value.get("message") or action_outcome_message).strip().lower()
    return action_outcome_status in {"applied", "noop", "no_op", "already_finished"} and message == "command already finished"


def _has_nonzero_exit_failure(value: Mapping[str, object]) -> bool:
    exit_code = _coerce_optional_int(value.get("exit_code"))
    if exit_code is None:
        exit_code = _coerce_optional_int(value.get("process_exit_code"))
    if exit_code in (None, 0):
        return False
    if _coerce_optional_bool(value.get("command_success")) is True:
        return False
    if _is_successful_control_action_with_process_exit(value):
        return False
    if _status(value) in _NON_TERMINAL_RESULT_STATUSES:
        return False
    return _has_command_result_shape(value)


def _lost_shell_owner(value: Mapping[str, object]) -> bool:
    if _status(value) != "lost":
        return False
    error = value.get("process_error")
    return (isinstance(error, Mapping) and error.get("kind") == "owner_lost") or (
        bool(value.get("command_id")) and value.get("shell_result_kind") in ("background_status", "background_logs")
    )


def _classify_result_outcome(value: Mapping[str, object]) -> str:
    status = _status(value)
    # A synthetic closure proves only that no durable result exists: the call may
    # have started and been lost. That is not a confirmed failure, so it must not
    # fall into the is_error branch below.
    if value.get("synthetic") is True and (
        status == "outcome_unknown" or _coerce_optional_bool(value.get("outcome_unknown")) is True
    ):
        return "outcome_unknown"
    if _coerce_optional_bool(value.get("is_error")) is True:
        return "timed_out" if status in _TIMEOUT_RESULT_STATUSES else "failed"
    if _is_interrupted_result(value):
        return "interrupted"
    if status in _PENDING_APPROVAL_STATUSES:
        return "pending_approval"
    if value.get("command_pending") is True or status in _NON_TERMINAL_RESULT_STATUSES:
        return "non_terminal"
    if _lost_shell_owner(value):
        return "failed"
    if _is_successful_control_action_with_process_exit(value):
        return "success"

    success = _coerce_optional_bool(value.get("success"))
    ok = _coerce_optional_bool(value.get("ok"))
    if status in _TIMEOUT_RESULT_STATUSES:
        return "timed_out"
    if success is False or ok is False or status in _FAILURE_RESULT_STATUSES:
        return "failed"
    if any(
        _has_error_value(value.get(key))
        for key in ("error_code", "error_message", "tool_error", "process_error", "error")
    ):
        return "failed"
    if _has_nonzero_exit_failure(value):
        return "failed"

    # An explicit success verdict owns the current operation boundary. Nested
    # process/job failure remains payload data for status/inspection actions.
    if success is True or ok is True:
        return "success"

    for key in _NESTED_RESULT_KEYS:
        nested = value.get(key)
        if not isinstance(nested, Mapping):
            continue
        nested_outcome = _classify_result_outcome(nested)
        if nested_outcome != "success":
            return nested_outcome
    return "success"


def _extract_failure_error_details(value: object) -> tuple[str | None, str | None]:
    if not isinstance(value, Mapping):
        return None, None

    error_code = coerce_payload_text(value.get("error_code"), default="").strip() or None
    error_message = coerce_payload_text(value.get("error_message"), default="").strip() or None
    error_value = value.get("error")
    if isinstance(error_value, Mapping):
        error_message = error_message or coerce_payload_text(error_value.get("message"), default="").strip() or None
        error_code = error_code or coerce_payload_text(error_value.get("code"), default="").strip() or None
    elif not error_message and _has_error_value(error_value):
        error_message = coerce_payload_text(error_value, default="").strip() or None

    if error_code or error_message:
        return error_code, error_message
    for key in _NESTED_RESULT_KEYS:
        nested_code, nested_message = _extract_failure_error_details(value.get(key))
        if nested_code or nested_message:
            return nested_code, nested_message
    return None, None


class ToolExecutorContractsMixin:
    @staticmethod
    def _coerce_result_dict(result: Any) -> dict[str, Any] | None:
        """Result를 failure-contract 판별 가능한 dict로 정규화."""
        normalized_result = normalize_tool_result_value(result)
        if isinstance(normalized_result, dict):
            return normalized_result
        return None

    def inspect_result_contract(self, result: Any) -> dict[str, Any]:
        """Interpret one canonical tool outcome while preserving the normalized payload."""
        result_dict = self._coerce_result_dict(result)
        if not result_dict:
            return {
                "is_contract_result": False,
                "outcome": "success",
                "failed": False,
                "error_code": None,
                "error_message": None,
                "result_dict": None,
            }

        outcome = _classify_result_outcome(result_dict)
        failed = outcome in {"failed", "timed_out"}
        error_code, error_message = _extract_failure_error_details(result_dict)
        if failed and not error_message:
            error_message = coerce_payload_text(result_dict.get("message"), default="").strip()
            if not error_message and _lost_shell_owner(result_dict):
                error_message = "Command tracking lost. Verify the process and its output before retrying."
                heartbeat = result_dict.get("heartbeat")
                reason = heartbeat.get("process_tree_reason") if isinstance(heartbeat, Mapping) else None
                if reason in ("process_not_found", "create_time_mismatch"):
                    error_message += f" Identity: {reason}; exit unknown."
            error_message = error_message or "Tool reported failure"
        error_payload = (
            normalize_error_payload(
                {"error": error_message, "error_code": error_code},
                default_code="tool_timeout" if outcome == "timed_out" else "tool_execution_error",
            )
            if failed
            else None
        )

        return {
            "is_contract_result": True,
            "outcome": outcome,
            "failed": failed,
            "error_code": error_payload.get("code") if isinstance(error_payload, dict) else None,
            "error_message": error_payload.get("message") if isinstance(error_payload, dict) else None,
            "result_dict": result_dict,
        }

    @staticmethod
    def _structured_failure_passthrough_category(manual: dict[str, Any] | None) -> str:
        if not isinstance(manual, dict):
            return ""
        category = str(manual.get("category") or manual.get("_category") or "").strip().lower()
        metadata = manual.get("metadata")
        if isinstance(metadata, dict):
            output_type = str(metadata.get("output_type", "")).strip().lower()
            if output_type == "terminal":
                return "terminal"
            if output_type in {"app", "artifact"}:
                return "viewport"
            if output_type == "planning":
                return "planning"
            if output_type == "browser":
                return "browser"
            if output_type == "multimedia":
                return "multimedia"
        if category:
            return category
        return ""

    @classmethod
    def _should_passthrough_structured_failure(cls, manual: dict[str, Any] | None) -> bool:
        metadata = manual.get("metadata") if isinstance(manual, dict) else None
        if isinstance(metadata, dict) and metadata.get("structured_failure_passthrough") is True:
            return True
        category = cls._structured_failure_passthrough_category(manual)
        if not category:
            return False
        is_corpus_manager = (
            category == "corpus_manager"
            or category.startswith("corpus_manager/")
            or category.endswith("/corpus_manager")
            or "/corpus_manager/" in category
        )
        return (
            category == "filesystem"
            or category.startswith("filesystem/")
            or category == "assets"
            or category.startswith("assets/")
            or category == "agent"
            or category.startswith("agent/")
            or category == "viewport"
            or category.startswith("viewport/")
            or category == "planning"
            or category.startswith("planning/")
            or category == "browser"
            or category.startswith("browser/")
            or category.endswith("/browser")
            or "/browser/" in category
            or category == "terminal"
            or category.startswith("terminal/")
            or category == "multimedia"
            or category.startswith("multimedia/")
            or category == "video_editing"
            or category.startswith("video_editing/")
            or category == "codex_compat"
            or category.startswith("codex_compat/")
            or is_corpus_manager
        )

    @staticmethod
    def _is_filesystem_manual(manual: dict[str, Any] | None) -> bool:
        if not isinstance(manual, dict):
            return False

        policy = manual.get("policy")
        if isinstance(policy, dict) and str(policy.get("policy_domain") or "").strip().lower() in {"filesystem", "file"}:
            return True

        if str(manual.get("category", "")).strip().lower() == "filesystem":
            return True

        provider = manual.get("tool_provider", {})
        if isinstance(provider, dict):
            module_path = str(provider.get("module", "")).lower()
            if "filesystem" in module_path:
                return True

        return False

    def _coerce_filesystem_execution_failure(
        self,
        *,
        error: Exception,
        manual: dict[str, Any],
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any] | None,
        started_at: float,
    ) -> dict[str, Any]:
        """filesystem 도구 실패를 예외 전파 대신 SSOT envelope로 강제 변환."""
        from kait_os_main.core.exceptions import ToolExecutionError
        from kait_os_main.tools.handlers.filesystem.contracts import ensure_filesystem_envelope, error_envelope
        from kait_os_main.tools.handlers.filesystem.core.errors import FS_INTERNAL_ERROR, coerce_filesystem_error

        trace_id = None
        if isinstance(context, dict):
            trace_id = context.get("trace_id") or context.get("execution_id") or context.get("request_id")
        if not trace_id and isinstance(tool_args, dict):
            trace_id = tool_args.get("trace_id")
        trace_id = str(trace_id) if trace_id else None

        if isinstance(error, ToolExecutionError):
            raw_result = error.context.get("result") if isinstance(error.context, dict) else None
            if raw_result is not None:
                return ensure_filesystem_envelope(raw_result, started_at=started_at, trace_id=trace_id)

        fs_error = coerce_filesystem_error(error, default_code=FS_INTERNAL_ERROR)
        logger.warning(
            "[ToolExecutor][filesystem] tool=%s failed code=%s msg=%s trace_id=%s",
            tool_name,
            fs_error.error_code,
            fs_error.error_message.splitlines()[0] if fs_error.error_message else "unknown",
            trace_id,
        )

        return error_envelope(
            fs_error.error_code,
            fs_error.error_message or f"Filesystem tool '{tool_name}' failed",
            started_at=started_at,
            data={
                "tool_name": tool_name,
                "tool_args": tool_args,
            },
            detail=fs_error.data
            or {
                "tool_name": tool_name,
                "tool_args": tool_args,
            },
            warnings=["tool_executor: filesystem failure coerced to envelope"],
            trace_id=trace_id,
        )

    def _raise_if_execution_failed(
        self,
        result: Any,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any] | None = None,
    ) -> None:
        """Raise on explicit failure contracts from handlers/tools."""
        inspection = self.inspect_result_contract(result)
        if not inspection.get("failed"):
            return

        if self._should_passthrough_structured_failure(manual):
            logger.info(
                "[ToolExecutor] explicit failure kept as structured payload tool=%s code=%s category=%s",
                tool_name,
                inspection.get("error_code"),
                self._structured_failure_passthrough_category(manual) or "unknown",
            )
            return

        from kait_os_main.core.exceptions import ToolExecutionError

        error_message = inspection.get("error_message") or "Tool reported failure"
        logger.warning(
            "[ToolExecutor] explicit tool failure tool=%s code=%s msg=%s",
            tool_name,
            inspection.get("error_code"),
            error_message,
        )
        raise ToolExecutionError(
            f"Tool '{tool_name}' reported failure: {error_message}",
            tool_name=tool_name,
            tool_args=tool_args,
            result=inspection.get("result_dict") or result,
            error_code=inspection.get("error_code"),
        )
