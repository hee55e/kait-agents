"""Canonical contract helpers for runtime-owned background tool tasks.

This module is intentionally small and dependency-light: it owns the shared
vocabulary, public ack shape, terminal-result SSOT metadata, and cache/idempotency
separation rules. Concrete tools still own their provider/session/process
adapters (shell command runner, discovery scan, GenerateTask, ai_network ticket,
browser session, assets long operation, ...).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, Final

from kait_os_main.utils.json_utils import safe_json_dumps

TOOL_BACKGROUND_TASK_CONTRACT_VERSION: Final[str] = "tool_background_task.v1"
TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE: Final[str] = "tool_background_task"
# Receipt-only settlements must not enter a legacy worker's wakeable event set.
TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE: Final[str] = "tool_background_task_receipt"
TOOL_BACKGROUND_TASK_RECEIPT_DELIVERY: Final[str] = "execution_journal_receipt_only"
TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND: Final[str] = "tool_result"
TOOL_BACKGROUND_TASK_ACK_STATUS: Final[str] = "background_running"
TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY: Final[str] = "execution_journal_tool_result_actor_wake"
TOOL_BACKGROUND_TASK_RESULT_OWNER_PREFIX: Final[str] = "execution_event_journal"

BACKGROUND_TASK_POLLING_ROLE: Final[str] = "manual_inspection_live_tail_recovery_control"
BACKGROUND_TASK_SEMANTIC_CACHE_BOUNDARY: Final[str] = "background_mode_excluded"

# Existing concrete handles mapped into the generic contract. This is a routing
# map, not a mandate to rename public fields immediately.
TOOL_BACKGROUND_TASK_HANDLE_MAP: Final[dict[str, dict[str, str]]] = {
    "shell": {
        "handle_field": "command_id",
        "adapter": "shell_background_task",
        "terminal_journal_event": "shell_background_task",
        "control_surface": "status/logs/input/kill",
    },
    "run_command": {
        "handle_field": "command_id",
        "adapter": "shell_background_task",
        "terminal_journal_event": "shell_background_task",
        "control_surface": "command_status/read_terminal/send_command_input/kill",
    },
    "discovery": {
        "handle_field": "job_id",
        "adapter": "discovery_scan_task",
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "control_surface": "status/job_id cursor or artifact recovery",
    },
    "generate": {
        "handle_field": "task_id",
        "adapter": "generate_task",
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "control_surface": "get_task/wait_task/cancel_task/retry_task/list_tasks",
    },
    "ai_network": {
        "handle_field": "ticket_id",
        "adapter": "ai_network_ticket",
        "terminal_journal_event": "worker_fact",
        "control_surface": "fetch_result/continue_ticket/open_tickets/list_tickets/cancel",
    },
    "browser": {
        "handle_field": "browser_action_id",
        "adapter": "browser_session_action",
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "control_surface": "get_state(browser_action_id) manual detail recovery",
    },
    "assets": {
        "handle_field": "asset_or_operation_id",
        "adapter": "assets_long_operation",
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "control_surface": "analyze/materialize/provision/perceive operation refs",
    },
    "subagent": {
        "handle_field": "worker_id",
        "adapter": "subagent_worker",
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "control_surface": "status/result/resume/cancel by worker_id",
    },
}

# Runtime controls change delivery mode or observer behavior. They must not be
# part of a semantic result cache key for the inner tool result.
_RUNTIME_CONTROL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "background",
        "execution_mode",
        "wait_timeout_seconds",
        "poll_interval_seconds",
        "wait_ms_before_async",
        "track_task",
        "idempotency_key",
    }
)


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def build_tool_background_task_ack(
    *,
    tool_task_id: str,
    tool_name: str,
    handle_field: str,
    handle_id: str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Return the fixed immediate ack shape for a detached tool call.

    The ack is deliberately not the terminal tool result. It is a compact receipt
    that tells the model/runtime which handle to keep for manual inspection while
    terminal delivery is owned by the execution journal wake path.
    """

    normalized_tool_task_id = _clean_text(tool_task_id)
    normalized_tool_name = _clean_text(tool_name)
    normalized_handle_field = _clean_text(handle_field)
    normalized_handle_id = _clean_text(handle_id) or normalized_tool_task_id
    if not normalized_tool_task_id:
        raise ValueError("tool_task_id is required")
    if not normalized_tool_name:
        raise ValueError("tool_name is required")
    if not normalized_handle_field:
        raise ValueError("handle_field is required")

    return {
        "success": True,
        "ok": True,
        "status": TOOL_BACKGROUND_TASK_ACK_STATUS,
        "result_pending": True,
        "tool_task_id": normalized_tool_task_id,
        "tool_name": normalized_tool_name,
        "handle": {
            "field": normalized_handle_field,
            "id": normalized_handle_id,
        },
        "tool_background_task": {
            "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
            "ack": True,
            "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        },
        "message": message
        or "Tool call is running in background; terminal result will auto-wake when available.",
    }


def build_tool_background_result_ssot(
    *,
    event_type: str,
    parent_execution_id: str,
    tool_task_id: str,
    tool_name: str,
    tool_call_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Build the terminal-result SSOT descriptor stored with journal facts."""

    normalized_event_type = _clean_text(event_type) or TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE
    normalized_parent = _clean_text(parent_execution_id)
    normalized_task = _clean_text(tool_task_id)
    normalized_tool_name = _clean_text(tool_name)
    if not normalized_parent:
        raise ValueError("parent_execution_id is required")
    if not normalized_task:
        raise ValueError("tool_task_id is required")
    if not normalized_tool_name:
        raise ValueError("tool_name is required")

    payload: dict[str, Any] = {
        "owner": f"{TOOL_BACKGROUND_TASK_RESULT_OWNER_PREFIX}.{normalized_event_type}",
        "scope": "parent_execution",
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "parent_execution_id": normalized_parent,
        "tool_task_id": normalized_task,
        "tool_name": normalized_tool_name,
        "terminal_actor_kind": TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND,
        "terminal_result_delivery": (
            TOOL_BACKGROUND_TASK_RECEIPT_DELIVERY
            if normalized_event_type == TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE
            else TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY
        ),
    }
    if tool_call_id not in (None, ""):
        payload["tool_call_id"] = str(tool_call_id)
    if idempotency_key not in (None, ""):
        payload["idempotency_key"] = str(idempotency_key)
    return payload


def build_tool_background_terminal_idempotency_key(
    *,
    parent_execution_id: str,
    tool_name: str,
    tool_task_id: str,
    terminal_status: str,
) -> str:
    """Idempotency key for terminal notification, separate from result cache."""

    return ":".join(
        (
            TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
            _clean_text(parent_execution_id) or "unknown_parent",
            _clean_text(tool_name) or "unknown_tool",
            _clean_text(tool_task_id) or "unknown_task",
            _clean_text(terminal_status) or "unknown_status",
        )
    )


def _strip_runtime_controls(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text in _RUNTIME_CONTROL_KEYS:
                continue
            if key_text == "runtime" and isinstance(item, Mapping):
                nested = _strip_runtime_controls(item)
                if nested:
                    cleaned[key_text] = nested
                continue
            cleaned[key_text] = _strip_runtime_controls(item)
        return cleaned
    if isinstance(value, list):
        return [_strip_runtime_controls(item) for item in value]
    return value


def build_tool_background_semantic_cache_basis(
    *,
    tool_name: str,
    normalized_args: Mapping[str, Any],
    environment_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Return the cache basis for the inner semantic tool result.

    Delivery controls such as background mode, wait timeouts, polling interval,
    and runtime idempotency keys are intentionally excluded. Inputs that change
    tool semantics (e.g. command text, prompt, cwd, timeout, files, provider args,
    environment fingerprint) remain.
    """

    basis: dict[str, Any] = {
        "tool_name": _clean_text(tool_name),
        "normalized_args": _strip_runtime_controls(dict(normalized_args)),
    }
    if environment_fingerprint not in (None, ""):
        basis["environment_fingerprint"] = str(environment_fingerprint)
    return basis


def digest_tool_background_semantic_cache_basis(basis: Mapping[str, Any]) -> str:
    serialized = safe_json_dumps(dict(basis), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def build_background_task_manifest_metadata(
    *,
    adapter: str,
    task_handle: str,
    terminal_journal_event: str,
    immediate_ack_result_kind: str = "background_start",
    polling_role: str = BACKGROUND_TASK_POLLING_ROLE,
) -> dict[str, Any]:
    """Canonical UTCP metadata block for background-compatible tools."""

    return {
        "compatible": True,
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "adapter": adapter,
        "task_handle": task_handle,
        "immediate_ack_result_kind": immediate_ack_result_kind,
        "terminal_journal_event": terminal_journal_event,
        "terminal_actor_kind": TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "polling_role": polling_role,
        "semantic_cache_boundary": BACKGROUND_TASK_SEMANTIC_CACHE_BOUNDARY,
    }


__all__ = [
    "BACKGROUND_TASK_POLLING_ROLE",
    "BACKGROUND_TASK_SEMANTIC_CACHE_BOUNDARY",
    "TOOL_BACKGROUND_TASK_ACK_STATUS",
    "TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE",
    "TOOL_BACKGROUND_TASK_CONTRACT_VERSION",
    "TOOL_BACKGROUND_TASK_HANDLE_MAP",
    "TOOL_BACKGROUND_TASK_RECEIPT_DELIVERY",
    "TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE",
    "TOOL_BACKGROUND_TASK_RESULT_OWNER_PREFIX",
    "TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND",
    "TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY",
    "build_background_task_manifest_metadata",
    "build_tool_background_result_ssot",
    "build_tool_background_semantic_cache_basis",
    "build_tool_background_task_ack",
    "build_tool_background_terminal_idempotency_key",
    "digest_tool_background_semantic_cache_basis",
]
