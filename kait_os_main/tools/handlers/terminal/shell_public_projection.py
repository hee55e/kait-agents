from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_SHELL_TOOL_NAMES = frozenset({
    "shell",
    "shell.run",
    "shell.run_and_wait",
    "shell.status",
    "shell.logs",
    "shell.input",
    "shell.kill",
    "run_command",
    "run_and_wait",
    "command_status",
    "read_terminal",
    "send_command_input",
})
_SHELL_CONTROL_ACTIONS = frozenset({"kill", "input"})
_SHELL_PENDING_STATUSES = frozenset({"pending", "running", "queued", "started", "in_progress"})
_SHELL_FAILURE_STATUSES = frozenset({"error", "failed", "failure", "timeout", "timed_out"})


def _normalized_tool_name(value: Any) -> str:
    return str(value or "").strip().lower()


def _action_from_tool_name(tool_name: str) -> str:
    return {
        "shell.run": "run",
        "shell.run_and_wait": "run_and_wait",
        "shell.status": "status",
        "shell.logs": "logs",
        "shell.input": "input",
        "shell.kill": "kill",
        "run_command": "run",
        "run_and_wait": "run_and_wait",
        "command_status": "status",
        "read_terminal": "logs",
        "send_command_input": "input",
    }.get(tool_name, "")


def _normalized_action(*, tool_name: str, tool_args: Any, result: Mapping[str, Any]) -> str:
    if isinstance(tool_args, Mapping):
        action = _normalized_tool_name(tool_args.get("action"))
        if action:
            return action
    action = _normalized_tool_name(result.get("action"))
    if action:
        return action
    return _action_from_tool_name(tool_name)


def _has_process_outcome(result: Mapping[str, Any]) -> bool:
    if isinstance(result.get("process_outcome"), Mapping):
        return True
    return any(key in result for key in ("exit_code", "process_exit_code", "exit_reason", "terminated"))


def _is_pending_result(result: Mapping[str, Any]) -> bool:
    status = _normalized_tool_name(result.get("status"))
    return bool(
        result.get("command_pending") is True
        or _normalized_tool_name(result.get("shell_result_kind")) == "background_start"
        or status in _SHELL_PENDING_STATUSES
    )


def _is_failed_command_result(result: Mapping[str, Any], *, action: str) -> bool:
    if action in _SHELL_CONTROL_ACTIONS:
        return False
    if _is_pending_result(result):
        return False
    if result.get("command_success") is False:
        return True
    status = _normalized_tool_name(result.get("status"))
    if status in _SHELL_FAILURE_STATUSES:
        return True
    exit_code = result.get("exit_code")
    return isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0


def is_shell_public_tool_name(tool_name: Any) -> bool:
    """Return whether a public tool alias belongs to the Shell result contract."""

    return _normalized_tool_name(tool_name) in _SHELL_TOOL_NAMES


def shell_public_projection_owns_result(*, tool_name: Any, tool_args: Any, result: Any) -> bool:
    """Return whether Shell has enough domain evidence to own final public projection."""

    normalized_tool_name = _normalized_tool_name(tool_name)
    if not is_shell_public_tool_name(normalized_tool_name) or not isinstance(result, Mapping):
        return False
    action = _normalized_action(tool_name=normalized_tool_name, tool_args=tool_args, result=result)
    if _is_pending_result(result) or _has_process_outcome(result):
        return True
    if action in _SHELL_CONTROL_ACTIONS:
        return result.get("action_success") is not None or isinstance(result.get("action_outcome"), Mapping)
    return False


def project_shell_public_result(*, tool_name: Any, tool_args: Any, result: Any) -> Any:
    """Remove duplicate shell outcome aliases from the default public payload.

    The handler result remains rich for internal execution, persistence, and control
    semantics. This projector only compacts the model/user-facing result boundary.
    """

    normalized_tool_name = _normalized_tool_name(tool_name)
    if not is_shell_public_tool_name(normalized_tool_name) or not isinstance(result, dict):
        return result

    action = _normalized_action(tool_name=normalized_tool_name, tool_args=tool_args, result=result)
    projected = dict(result)

    # status is the canonical invocation/command-state owner. The three boolean
    # aliases carried the same fact for ordinary foreground failures and successes.
    projected.pop("success", None)
    projected.pop("ok", None)
    if not _is_pending_result(result):
        projected.pop("command_success", None)

    # Control actions have two distinct outcomes. Keep only their structured
    # owners instead of repeating them through top-level boolean/exit aliases.
    if action in _SHELL_CONTROL_ACTIONS:
        projected.pop("action_success", None)
        if isinstance(projected.get("process_outcome"), Mapping):
            projected.pop("exit_code", None)
            projected.pop("process_exit_code", None)
            projected.pop("exit_reason", None)
            projected.pop("terminated", None)

    # process_outcome repeats top-level status/exit_code for run/run_and_wait/status/logs.
    # It remains necessary on control actions, where action outcome and subprocess
    # outcome are intentionally separate facts.
    if action not in _SHELL_CONTROL_ACTIONS:
        projected.pop("process_outcome", None)
        projected.pop("process_exit_code", None)

    # stderr/stdout plus exit_code are the evidence for an executed command failure.
    # process_error and the generic error message were derived aliases of that same
    # evidence; tool/runtime failures without a subprocess outcome retain error.
    if _is_failed_command_result(result, action=action) and _has_process_outcome(result):
        projected.pop("process_error", None)
        projected.pop("error", None)

    return projected


__all__ = ["is_shell_public_tool_name", "project_shell_public_result", "shell_public_projection_owns_result"]
