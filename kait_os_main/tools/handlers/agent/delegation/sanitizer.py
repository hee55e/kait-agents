from __future__ import annotations

from typing import Any

from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.utils.text_truncation import contains_omitted_chars_preview_marker, truncate_text_middle

from .constants import (
    FAILURE_TEXT_MARKERS,
    STRIP_KEYS,
    TERMINAL_STATUSES,
    THINKING_SEGMENT_TYPES,
    TRACE_SEGMENT_TYPES,
)

DEBUG_PAYLOAD_KEYS = {
    "progress",
    "had_worker_errors",
    "worker_error_count",
    "worker_errors",
    "orchestration_dashboard",
    "trace_segments",
    "trace_summary",
    "trace_cursor",
    "trace_cursor_next",
    "trace_total",
    "trace_truncated",
    "live_trace_segments",
    "flow_markdown",
    "process_trace",
    "trace_highlights",
    "error_info",
    "error_traceback",
}

_OMIT = object()


def sanitize_delegation_payload(
    value: Any,
    *,
    include_trace_segments: bool,
    depth: int = 0,
    _seen: set[int] | None = None,
) -> Any:
    del depth

    if _seen is None:
        _seen = set()

    if isinstance(value, list):
        container_id = id(value)
        if container_id in _seen:
            return _OMIT
        _seen.add(container_id)
        sanitized_list = []
        try:
            for item in value:
                sanitized_item = sanitize_delegation_payload(
                    item,
                    include_trace_segments=include_trace_segments,
                    _seen=_seen,
                )
                if sanitized_item is _OMIT or sanitized_item is None:
                    continue
                sanitized_list.append(sanitized_item)
            return sanitized_list
        finally:
            _seen.remove(container_id)

    if isinstance(value, dict):
        container_id = id(value)
        if container_id in _seen:
            return _OMIT
        _seen.add(container_id)
        segment_type = str(value.get("type") or "").strip().lower()
        try:
            if segment_type in THINKING_SEGMENT_TYPES:
                return None
            if not include_trace_segments and segment_type in TRACE_SEGMENT_TYPES:
                return None

            sanitized_dict: dict[str, Any] = {}
            for key, raw_val in value.items():
                if key in STRIP_KEYS:
                    continue
                sanitized_val = sanitize_delegation_payload(
                    raw_val,
                    include_trace_segments=include_trace_segments,
                    _seen=_seen,
                )
                if sanitized_val is _OMIT or (sanitized_val is None and isinstance(raw_val, dict)):
                    continue
                sanitized_dict[key] = sanitized_val
            return sanitized_dict
        finally:
            _seen.remove(container_id)

    return value


def sanitize_trace_payload(value: Any, *, depth: int = 0, _seen: set[int] | None = None) -> Any:
    del depth

    if _seen is None:
        _seen = set()

    if isinstance(value, list):
        container_id = id(value)
        if container_id in _seen:
            return _OMIT
        _seen.add(container_id)
        try:
            sanitized_list = []
            for item in value:
                sanitized_item = sanitize_trace_payload(item, _seen=_seen)
                if sanitized_item is _OMIT:
                    continue
                sanitized_list.append(sanitized_item)
            return sanitized_list
        finally:
            _seen.remove(container_id)

    if isinstance(value, dict):
        container_id = id(value)
        if container_id in _seen:
            return _OMIT
        _seen.add(container_id)
        sanitized: dict[str, Any] = {}
        try:
            for key, raw_val in value.items():
                if key in STRIP_KEYS:
                    continue
                sanitized_val = sanitize_trace_payload(raw_val, _seen=_seen)
                if sanitized_val is _OMIT:
                    continue
                sanitized[key] = sanitized_val
            return sanitized
        finally:
            _seen.remove(container_id)

    if isinstance(value, (str, int, float, bool)) or value is None:
        return value

    return str(value)


def truncate_text(value: str, *, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(value) <= max_chars:
        return value
    return truncate_text_middle(value, max_chars=max_chars).rstrip()


def extract_error_text(value: Any, *, max_chars: int = 360) -> str | None:
    if max_chars <= 0:
        return None

    parts: list[str] = []

    def _append(raw: Any) -> None:
        if raw is None:
            return
        text = str(raw).strip()
        if text:
            parts.append(text)

    if isinstance(value, dict):
        for key in (
            "error_message",
            "error",
            "message",
            "detail",
            "reason",
            "reason_category",
            "error_code",
            "code",
            "type",
        ):
            raw = value.get(key)
            if isinstance(raw, dict):
                _append(raw.get("message"))
                _append(raw.get("code"))
                _append(raw.get("type"))
            elif isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict):
                        _append(item.get("message"))
                        _append(item.get("code"))
                        _append(item.get("type"))
                    else:
                        _append(item)
            else:
                _append(raw)

        # 429/API 오류 구조 특화 처리
        nested_error = value.get("error")
        if isinstance(nested_error, dict):
            _append(nested_error.get("type"))
            _append(nested_error.get("message"))
            _append(nested_error.get("code"))
            # resets_at 등 추가 필드 감지
            for extra_key in ("resets_at", "resets_in_seconds", "plan_type"):
                if extra_key in nested_error:
                    _append(f"{extra_key}: {nested_error[extra_key]}")
            
            details = nested_error.get("details")
            if isinstance(details, dict):
                _append(details.get("message"))
                _append(details.get("code"))
    elif isinstance(value, (str, int, float, bool)):
        _append(value)

    merged = " | ".join(parts).strip()
    if not merged:
        return None
    if max_chars is None or len(merged) <= max_chars:
        return merged
    return truncate_text(merged, max_chars=max_chars)


def extract_output_text(value: Any, *, max_chars: int | None = None) -> str | None:
    if max_chars is not None and max_chars <= 0:
        return None

    parts: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            text = node.strip()
            if text:
                parts.append(text)
            return

        if isinstance(node, list):
            for item in node:
                _walk(item)
            return

        if isinstance(node, dict):
            segment_type = str(node.get("type") or "").strip().lower()
            if segment_type == "text":
                text = node.get("text")
                if isinstance(text, str) and text.strip():
                    stripped = text.strip()
                    parts.append(stripped)
                return

            if "text" in node and isinstance(node.get("text"), str):
                text = str(node.get("text")).strip()
                if text:
                    parts.append(text)

            for key in ("content", "final_output", "output"):
                if key in node:
                    _walk(node.get(key))

    _walk(value)
    merged = "\n".join(part for part in parts if part).strip()
    if not merged:
        return None
    if max_chars is None or len(merged) <= max_chars:
        return merged
    return truncate_text(merged, max_chars=max_chars)


def normalize_compact_text(value: str) -> str:
    return " ".join(str(value).split())


def has_overlapping_output_text(*, final_output: Any, output_text: Any) -> bool:
    if not isinstance(output_text, str) or not output_text.strip():
        return False

    extracted = extract_output_text(final_output, max_chars=max(4000, len(output_text) + 256))
    if not extracted and isinstance(final_output, dict):
        # Some legacy/tool-result envelopes store a text alias inside final_output
        # itself, e.g. {"output_text": "..."}. Treat that as the structured
        # result's visible text so a sibling/top-level output_text does not
        # become a second model-facing owner for the same words.
        embedded_output_text = final_output.get("output_text")
        if isinstance(embedded_output_text, str) and embedded_output_text.strip():
            extracted = embedded_output_text.strip()
    if not extracted:
        return False

    normalized_extracted = normalize_compact_text(extracted)
    normalized_output_text = normalize_compact_text(output_text)
    if not normalized_extracted or not normalized_output_text:
        return False

    return (
        normalized_extracted == normalized_output_text
        or normalized_extracted in normalized_output_text
        or normalized_output_text in normalized_extracted
    )


def is_tool_call_only_output(value: Any) -> bool:
    """A call-shaped transcript is not a delegated terminal answer.

    Inspect only the content surface, never arbitrary nested result data: a
    legitimate structured answer may quote tools or contain an `input` field.
    """
    blocks = value if isinstance(value, list) else [value]
    return bool(blocks) and all(
        isinstance(block, dict)
        and str(block.get("type") or "").strip().lower() in {"tool_use", "function_call"}
        for block in blocks
    )


def has_meaningful_structural_result(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(has_meaningful_structural_result(item) for item in value)
    if isinstance(value, dict):
        if not value:
            return False
        return any(has_meaningful_structural_result(item) for item in value.values())
    return True


def prune_redundant_output_text(*, payload: dict[str, Any], include_output_text: bool) -> None:
    if not include_output_text:
        payload.pop("output_text", None)
        return

    final_output = payload.get("final_output")
    raw_output_text = payload.get("output_text")
    output_text = raw_output_text if isinstance(raw_output_text, str) and raw_output_text.strip() else None
    if output_text is None:
        output_text = extract_output_text(final_output)

    if not isinstance(output_text, str) or not output_text.strip():
        payload.pop("output_text", None)
        return

    if has_meaningful_structural_result(final_output) and has_overlapping_output_text(
        final_output=final_output, output_text=output_text
    ):
        payload.pop("output_text", None)
        return

    payload["output_text"] = output_text


def prune_redundant_debug_output_text(
    *,
    debug_payload: dict[str, Any],
    final_output: Any,
    include_output_text: bool,
) -> None:
    if not include_output_text:
        debug_payload.pop("output_text", None)
        return

    raw_output_text = debug_payload.get("output_text")
    if not isinstance(raw_output_text, str) or not raw_output_text.strip():
        debug_payload.pop("output_text", None)
        return

    # debug.output_text는 meaningful final_output이 없는 경우에만 fallback note로 허용한다.
    # final_output이 이미 구조적으로 의미 있는 결과를 담고 있으면 상위 응답 계층이
    # 별도 텍스트처럼 부각시켜 중복 메시지 노이즈를 만들 수 있으므로 제거한다.
    if has_meaningful_structural_result(final_output):
        debug_payload.pop("output_text", None)
        return


def _is_terminal_status(status: Any) -> bool:
    return str(status) in TERMINAL_STATUSES


def build_state_payload(
    *,
    state: Any,
    include_process_trace: bool,
    include_output_text: bool,
) -> dict[str, Any]:
    status = str(state.status)
    sanitized_final_output = sanitize_delegation_payload(
        state.final_output,
        include_trace_segments=include_process_trace,
    )
    if status == ExecutionStatus.COMPLETED and (
        contains_omitted_chars_preview_marker(sanitized_final_output)
        or is_tool_call_only_output(sanitized_final_output)
    ):
        sanitized_final_output = None
    payload: dict[str, Any] = {
        "success": _is_terminal_status(status) or (status not in {
            ExecutionStatus.FAILED,
            ExecutionStatus.INTERRUPTED,
            ExecutionStatus.TIMEOUT,
        }),
        "ticket_id": str(state.execution_id),
        "status": status,
        "is_terminal": _is_terminal_status(status),
        "target_ai_id": str(state.ai_instance_id),
    }
    if state.session_id:
        payload["session_id"] = str(state.session_id)

    if status == ExecutionStatus.COMPLETED:
        if sanitized_final_output not in (None, "", []):
            payload["final_output"] = sanitized_final_output
    else:
        if sanitized_final_output not in (None, "", []):
            payload["final_output"] = sanitized_final_output
        if state.error_info:
            payload["error_info"] = state.error_info
            # Terminal worker failure is an observed worker outcome, not a failure of
            # the fetch/status tool call itself. Keep the public tool-error owner free
            # for request/handler failures and expose the worker outcome separately.
            error_text = extract_error_text(state.error_info, max_chars=1000)
            if error_text:
                payload["worker_error"] = error_text

    output_text = extract_output_text(sanitized_final_output)
    if include_output_text and output_text:
        payload["output_text"] = output_text

    if include_process_trace:
        payload["process_trace"] = {
            "run_cache": sanitize_delegation_payload(state.run_cache, include_trace_segments=True),
        }

    return payload


def extract_debug_payload(*, payload: dict[str, Any]) -> dict[str, Any]:
    debug_payload: dict[str, Any] = {}
    for key in list(payload.keys()):
        if key in DEBUG_PAYLOAD_KEYS:
            debug_payload[key] = payload.pop(key)
    return debug_payload


def build_delegation_summary(*, payload: dict[str, Any]) -> str:
    status = str(payload.get("status") or "").strip() or "unknown"

    error_text = payload.get("worker_error")
    if not isinstance(error_text, str) or not error_text.strip():
        error_text = payload.get("error")
    if not isinstance(error_text, str) or not error_text.strip():
        error_text = extract_error_text(payload.get("error_info"), max_chars=240)

    incomplete_reason = payload.get("incomplete_reason")
    if isinstance(incomplete_reason, str) and incomplete_reason.strip():
        return f"{status}: incomplete ({incomplete_reason.strip()})"
    if isinstance(error_text, str) and error_text.strip():
        return f"{status}: {truncate_text(error_text.strip(), max_chars=240)}"
    if payload.get("is_terminal"):
        return f"{status}: terminal"
    return f"{status}: in progress"



def looks_like_failure_output_text(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return any(marker in text for marker in FAILURE_TEXT_MARKERS)
