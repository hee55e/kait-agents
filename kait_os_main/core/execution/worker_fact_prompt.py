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


def _compact_worker_result_for_prompt(result: Any) -> dict[str, Any]:
    """Return the minimal model-facing worker result while metadata keeps forensic detail."""

    if not isinstance(result, dict):
        return {"final_output": result}

    compact: dict[str, Any] = {}
    for key in ("status", "success", "is_terminal", "final_output",
                "prior_result_revisions", "prior_result_revisions_window_truncated"):
        if key in result:
            compact[key] = result[key]

    for key in ("error", "error_info", "error_code", "message"):
        value = result.get(key)
        if value not in (None, "", [], {}):
            compact[key] = value

    if "final_output" not in compact:
        for key in ("output", "result", "text", "summary"):
            value = result.get(key)
            if value not in (None, "", [], {}):
                compact["final_output"] = value
                break

    if not compact:
        compact["final_output"] = result
    return compact


def build_terminal_parent_worker_fact_continuation_user_message(
    *,
    worker_fact_data: dict[str, Any],
) -> str:
    result = worker_fact_data.get("result") if isinstance(worker_fact_data, dict) else None
    result_record = result if isinstance(result, dict) else {}
    result_ssot = worker_fact_data.get("result_ssot") if isinstance(worker_fact_data, dict) else None
    result_ssot_record = result_ssot if isinstance(result_ssot, dict) else {}
    ticket_id = worker_fact_data.get("ticket_id") if isinstance(worker_fact_data, dict) else None
    worker_execution_id = worker_fact_data.get("worker_execution_id") if isinstance(worker_fact_data, dict) else ticket_id
    tool_call_id = worker_fact_data.get("tool_call_id") if isinstance(worker_fact_data, dict) else None
    worker_status = worker_fact_data.get("worker_status") if isinstance(worker_fact_data, dict) else None
    delivery_mode = worker_fact_data.get("delivery_mode") if isinstance(worker_fact_data, dict) else None
    worker_elapsed_ms = worker_fact_data.get("worker_elapsed_ms") if isinstance(worker_fact_data, dict) else None
    if worker_elapsed_ms is None:
        worker_elapsed_ms = result_ssot_record.get("worker_elapsed_ms")
    return (
        "<worker_fact_terminal_parent_continuation "
        "event_type=\"worker_terminal\" "
        f"delivery_mode={json.dumps(str(delivery_mode or 'queued_continuation'), ensure_ascii=False)} "
        f"ticket_id={json.dumps(str(ticket_id or worker_execution_id or ''), ensure_ascii=False)} "
        f"status={json.dumps(str(worker_status or result_record.get('status') or ''), ensure_ascii=False)}"
        f"{_optional_prompt_attr('elapsed_ms', worker_elapsed_ms)}>\n"
        "Use <worker_result> as the delegated worker result SSOT. "
        "Do not relaunch, continue, or fetch the worker unless the Owner explicitly asks.\n"
        "This delivery ends the worker's assignment, not yours, and does not schedule another wake. "
        "If the Owner's request is unfinished and actionable, continue your own work now. "
        "Before promising to resume, verify a separate live continuation; otherwise state what is blocked or stopped.\n"
        "File state may have changed while this worker was running: the Owner or another actor could have edited "
        "files in the meantime. Re-read a file before overwriting it and do not assume the content you last saw is still current.\n\n"
        "<worker_result>\n"
        f"{_json_for_prompt(_compact_worker_result_for_prompt(result))}\n"
        "</worker_result>\n"
        "</worker_fact_terminal_parent_continuation>"
    )


__all__ = ["build_terminal_parent_worker_fact_continuation_user_message"]
