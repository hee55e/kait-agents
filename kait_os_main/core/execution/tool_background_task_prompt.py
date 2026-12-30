from __future__ import annotations

import json
from typing import Any

from kait_os_main.utils.json_utils import safe_json_dumps


def _json_for_prompt(value: Any) -> str:
    try:
        return safe_json_dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    except Exception:
        return json.dumps({"_non_serializable_type": type(value).__name__}, ensure_ascii=False)


def _optional_attr(name: str, value: Any) -> str:
    if value in (None, ""):
        return ""
    return f" {name}={json.dumps(str(value), ensure_ascii=False)}"


def _compact_result_for_prompt(task_fact_data: dict[str, Any]) -> dict[str, Any]:
    result = task_fact_data.get("result_summary") if isinstance(task_fact_data, dict) else None
    if isinstance(result, dict) and result:
        return result
    snapshot = task_fact_data.get("snapshot") if isinstance(task_fact_data, dict) else None
    if isinstance(snapshot, dict) and snapshot:
        compact: dict[str, Any] = {}
        for key in (
            "status",
            "success",
            "action",
            "summary",
            "tool_task_id",
            "job_id",
            "task_id",
            "ticket_id",
            "command_id",
        ):
            value = snapshot.get(key)
            if value not in (None, "", [], {}):
                compact[key] = value
        return compact or {"status": task_fact_data.get("status") or "unknown"}
    return {"status": task_fact_data.get("status") or "unknown"}


def build_tool_background_task_continuation_user_message(
    *,
    task_fact_data: dict[str, Any],
) -> str:
    tool_name = task_fact_data.get("tool_name") if isinstance(task_fact_data, dict) else None
    tool_task_id = task_fact_data.get("tool_task_id") if isinstance(task_fact_data, dict) else None
    status = task_fact_data.get("status") if isinstance(task_fact_data, dict) else None
    return (
        "<tool_background_task_notification "
        "event_type=\"tool_background_terminal\" "
        f"tool_name={json.dumps(str(tool_name or ''), ensure_ascii=False)} "
        f"tool_task_id={json.dumps(str(tool_task_id or ''), ensure_ascii=False)} "
        f"status={json.dumps(str(status or ''), ensure_ascii=False)}"
        f"{_optional_attr('action', task_fact_data.get('action') if isinstance(task_fact_data, dict) else None)}>\n"
        "A background tool task reached a terminal state. "
        "Use <tool_result> as the compact terminal result SSOT. "
        "Do not poll status/fetch APIs merely to wait; call them only for manual inspection, recovery, or additional result detail.\n\n"
        "<tool_result>\n"
        f"{_json_for_prompt(_compact_result_for_prompt(task_fact_data))}\n"
        "</tool_result>\n"
        "</tool_background_task_notification>"
    )


__all__ = ["build_tool_background_task_continuation_user_message"]
