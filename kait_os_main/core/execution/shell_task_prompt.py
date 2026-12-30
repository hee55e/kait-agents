from __future__ import annotations

import json
from typing import Any

from kait_os_main.utils.json_utils import safe_json_dumps


def _json_for_prompt(value: Any) -> str:
    try:
        return safe_json_dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    except Exception:
        return json.dumps({"_non_serializable_type": type(value).__name__}, ensure_ascii=False)


def _optional_prompt_attr(name: str, value: Any) -> str:
    if value in (None, ""):
        return ""
    return f" {name}={json.dumps(str(value), ensure_ascii=False)}"


def _compact_shell_result_for_prompt(shell_fact_data: dict[str, Any]) -> dict[str, Any]:
    snapshot = shell_fact_data.get("snapshot") if isinstance(shell_fact_data, dict) else None
    snapshot_record = snapshot if isinstance(snapshot, dict) else {}
    compact: dict[str, Any] = {}
    for key in (
        "status",
        "command_success",
        "exit_code",
        "timed_out",
        "terminated_by_user",
        "duration_ms",
        "command_id",
    ):
        value = snapshot_record.get(key)
        if value not in (None, "", [], {}):
            compact[key] = value
    for key in ("stdout_tail", "stderr_tail", "capture_path", "capture_error", "output_watch"):
        value = snapshot_record.get(key)
        if value not in (None, "", [], {}):
            compact[key] = value
    if not compact:
        compact["status"] = shell_fact_data.get("status") or "unknown"
    return compact


def build_shell_background_task_continuation_user_message(
    *,
    shell_fact_data: dict[str, Any],
) -> str:
    command_id = shell_fact_data.get("command_id") if isinstance(shell_fact_data, dict) else None
    status = shell_fact_data.get("status") if isinstance(shell_fact_data, dict) else None
    exit_code = shell_fact_data.get("exit_code") if isinstance(shell_fact_data, dict) else None
    return (
        "<shell_background_task_notification "
        "event_type=\"shell_background_terminal\" "
        f"command_id={json.dumps(str(command_id or ''), ensure_ascii=False)} "
        f"status={json.dumps(str(status or ''), ensure_ascii=False)}"
        f"{_optional_prompt_attr('exit_code', exit_code)}>\n"
        "A background shell command reached a terminal state. "
        "Use <shell_result> as the compact result SSOT. "
        "Do not poll shell.status/logs merely to wait; call shell.logs/status only if final output details are needed.\n\n"
        "<shell_result>\n"
        f"{_json_for_prompt(_compact_shell_result_for_prompt(shell_fact_data))}\n"
        "</shell_result>\n"
        "</shell_background_task_notification>"
    )


def build_shell_output_match_user_message(
    *,
    match_fact_data: dict[str, Any],
) -> str:
    record = match_fact_data if isinstance(match_fact_data, dict) else {}
    batch = {
        key: record.get(key)
        for key in ("pattern", "lines", "matched_lines_total", "suppressed_lines", "notification_seq", "notify_limit")
        if record.get(key) not in (None, "", [], {})
    }
    return (
        "<shell_output_notification "
        "event_type=\"shell_output_match\" "
        f"command_id={json.dumps(str(record.get('command_id') or ''), ensure_ascii=False)}"
        f"{_optional_prompt_attr('notification_seq', record.get('notification_seq'))}>\n"
        "A background shell command printed output lines matching its notify_pattern. "
        "This is not a terminal state: the terminal result always arrives as a separate shell_background_task notification. "
        "Act on <matched_output> if it matters; use shell.logs for surrounding context or shell.kill to stop it.\n\n"
        "<matched_output>\n"
        f"{_json_for_prompt(batch)}\n"
        "</matched_output>\n"
        "</shell_output_notification>"
    )


__all__ = [
    "build_shell_background_task_continuation_user_message",
    "build_shell_output_match_user_message",
]
