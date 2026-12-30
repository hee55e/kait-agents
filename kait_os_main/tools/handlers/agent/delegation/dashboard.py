from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.common.checkpoints import get_recursion_checkpoint_store
from kait_os_main.core.common.events import extract_event_payload, normalize_event_envelope
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.events.event_bus import get_event_bus

from .constants import (
    HIGHLIGHT_TRACE_TYPES,
    LOW_SIGNAL_TRACE_TYPES,
    MAX_SANITIZE_DEPTH,
    MAX_TRACE_LIMIT,
    PROGRESS_DONE_TYPES,
    PROGRESS_FAIL_TYPES,
    PROGRESS_LABEL_BY_TYPE,
    PROGRESS_MAX_ITEMS,
    PROGRESS_TRACE_TYPES,
    THINKING_SEGMENT_TYPES,
    TRACE_EVENT_TYPE_MAP,
    TRACE_SEGMENT_TYPES,
)
from .sanitizer import extract_error_text, extract_output_text, sanitize_trace_payload, truncate_text

_RECOVERABLE_RECURSION_STATUSES = {
    str(ExecutionStatus.FAILED),
    str(ExecutionStatus.INTERRUPTED),
    str(ExecutionStatus.TIMEOUT),
}


class _DelegationObservabilityState:
    def __init__(self, base: Any, *, run_cache: dict[str, Any]) -> None:
        self._base = base
        self.run_cache = run_cache

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


def build_trace_segment_from_event(
    event: Any,
    *,
    include_thinking_trace: bool,
    include_details: bool,
    include_low_signal: bool,
    source: str,
) -> dict[str, Any] | None:
    if not isinstance(event, dict):
        return None

    event_type = str(event.get("event") or "").strip().lower()
    mapped_type = TRACE_EVENT_TYPE_MAP.get(event_type)
    if not mapped_type:
        return None
    if mapped_type == "thinking" and not include_thinking_trace:
        return None
    if mapped_type in LOW_SIGNAL_TRACE_TYPES and not include_low_signal:
        return None

    payload = extract_event_payload(event)
    payload_dict = payload if isinstance(payload, dict) else {}
    projected: dict[str, Any] = {"source": source, "type": mapped_type, "event": event_type}
    event_id = event.get("id") or event.get("event_id")
    if isinstance(event_id, str) and event_id.strip():
        projected["event_id"] = event_id.strip()

    for key in (
        "step",
        "current_step",
        "llm_iteration",
        "iteration",
        "recursion_id",
        "depth",
        "recursion_depth",
        "call_depth",
        "node_id",
        "current_node_id",
        "tool_call_id",
        "parent_tool_call_id",
        "parent_call_id",
        "tool_name",
        "status",
        "timestamp",
        "error_code",
        "error_message",
        "error",
        "message",
        "reason",
        "reason_category",
        "code",
        "retryable",
        "scope",
        "scope_key",
    ):
        value = payload_dict.get(key)
        if value is not None:
            projected[key] = value

    name = payload_dict.get("name") or payload_dict.get("processor_name")
    if name is not None:
        projected["name"] = name

    summary = extract_output_text(payload_dict, max_chars=360) or extract_error_text(payload_dict, max_chars=360)
    if summary:
        projected["summary"] = summary
    if include_details:
        projected["data"] = sanitize_trace_payload(payload_dict)

    return projected


def build_trace_segment_from_segment(
    segment: Any,
    *,
    include_trace_segments: bool,
    include_thinking_trace: bool,
    include_details: bool,
    source: str,
) -> dict[str, Any] | None:
    if not isinstance(segment, dict):
        return None

    segment_type = str(segment.get("type") or "").strip().lower()
    if not segment_type:
        return None
    if segment_type in THINKING_SEGMENT_TYPES and not include_thinking_trace:
        return None
    if not include_trace_segments and segment_type in TRACE_SEGMENT_TYPES:
        return None

    projected: dict[str, Any] = {"source": source, "type": segment_type}
    for key in (
        "step",
        "current_step",
        "llm_iteration",
        "iteration",
        "recursion_id",
        "depth",
        "recursion_depth",
        "call_depth",
        "node_id",
        "tool_call_id",
        "parent_tool_call_id",
        "parent_call_id",
        "tool_name",
        "status",
        "timestamp",
        "error_code",
        "error_message",
        "error",
        "message",
        "reason",
        "reason_category",
        "code",
        "retryable",
        "scope",
        "scope_key",
    ):
        value = segment.get(key)
        if value is not None:
            projected[key] = value

    name = segment.get("name") or segment.get("processor_name")
    if name is not None:
        projected["name"] = name

    summary = extract_output_text(segment, max_chars=360) or extract_error_text(segment, max_chars=360)
    if summary:
        projected["summary"] = summary
    if include_details:
        projected["data"] = sanitize_trace_payload(segment)

    return projected


def collect_trace_segments_from_value(
    value: Any,
    *,
    include_trace_segments: bool,
    include_thinking_trace: bool,
    include_details: bool,
    include_low_signal: bool,
    source: str,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []

    def _append(segment: dict[str, Any] | None) -> None:
        if segment is not None:
            collected.append(segment)

    def _walk(node: Any, *, depth: int) -> None:
        if depth >= MAX_SANITIZE_DEPTH:
            return

        if isinstance(node, dict):
            _append(
                build_trace_segment_from_segment(
                    node,
                    include_trace_segments=include_trace_segments,
                    include_thinking_trace=include_thinking_trace,
                    include_details=include_details,
                    source=source,
                )
            )
            _append(
                build_trace_segment_from_event(
                    node,
                    include_thinking_trace=include_thinking_trace,
                    include_details=include_details,
                    include_low_signal=include_low_signal,
                    source=source,
                )
            )
            for raw_val in node.values():
                if isinstance(raw_val, (dict, list)):
                    _walk(raw_val, depth=depth + 1)
            return

        if isinstance(node, list):
            for item in node:
                _walk(item, depth=depth + 1)

    _walk(value, depth=0)
    return collected


def merge_trace_segments(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for group in groups:
        for segment in group:
            if isinstance(segment, dict):
                merged.append(segment)
    return merged


def dedupe_trace_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen_event_ids: set[str] = set()
    seen_call_keys: set[tuple[str, str, str, int, int, str, str]] = set()
    seen_fallback_keys: set[tuple[str, str, str, int, int, str, str, str]] = set()

    for segment in segments:
        if not isinstance(segment, dict):
            continue

        event_id = str(segment.get("event_id") or segment.get("id") or "").strip()
        if event_id:
            if event_id in seen_event_ids:
                continue
            seen_event_ids.add(event_id)
            deduped.append(segment)
            continue

        seg_type = str(segment.get("type") or "").strip().lower()
        status = str(segment.get("status") or "").strip().lower()
        iteration = _coerce_positive_int(segment.get("llm_iteration") or segment.get("iteration")) or 0
        step = _coerce_positive_int(segment.get("step") or segment.get("current_step")) or 0
        node_id = str(segment.get("node_id") or segment.get("current_node_id") or "").strip()
        timestamp = str(segment.get("timestamp") or "").strip()

        tool_call_id = str(segment.get("tool_call_id") or "").strip()
        if tool_call_id:
            key = (seg_type, tool_call_id, status, iteration, step, node_id, timestamp)
            if key in seen_call_keys:
                continue
            seen_call_keys.add(key)
            deduped.append(segment)
            continue

        summary = str(segment.get("summary") or "").strip()
        if not summary:
            summary = truncate_text(extract_output_text(segment, max_chars=360) or extract_error_text(segment, max_chars=360) or "", max_chars=360)
        if summary and seg_type not in TRACE_SEGMENT_TYPES:
            fallback_key = (seg_type, summary, status, iteration, step, node_id, timestamp, str(segment.get("source") or "").strip())
            if fallback_key in seen_fallback_keys:
                continue
            seen_fallback_keys.add(fallback_key)

        deduped.append(segment)

    return deduped


def paginate_trace_segments(
    segments: list[dict[str, Any]],
    *,
    trace_cursor: int,
    trace_limit: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    total = len(segments)
    start = min(max(0, trace_cursor), total)
    end = min(total, start + trace_limit)
    page = segments[start:end]
    next_cursor: int | None = end if end < total else None
    meta = {
        "trace_cursor": start,
        "trace_total": total,
        "trace_truncated": next_cursor is not None,
    }
    if next_cursor is not None:
        meta["trace_cursor_next"] = next_cursor
    return page, meta


def build_trace_summary(*, segments: list[dict[str, Any]], returned_count: int, live_count: int) -> dict[str, Any]:
    by_type: dict[str, int] = {}
    for segment in segments:
        seg_type = str(segment.get("type") or "unknown")
        by_type[seg_type] = by_type.get(seg_type, 0) + 1
    return {
        "total_segments": len(segments),
        "returned_segments": returned_count,
        "live_segments": live_count,
        "types": by_type,
    }


def build_trace_highlights(*, segments: list[dict[str, Any]], max_items: int = 10) -> list[str]:
    highlights: list[str] = []
    for segment in segments:
        seg_type = str(segment.get("type") or "").strip().lower()
        if seg_type not in HIGHLIGHT_TRACE_TYPES:
            continue

        if seg_type in {"tool_call", "native_tool_call"}:
            label = "도구 호출"
        elif seg_type in {"tool_output", "native_tool_result"}:
            label = "도구 결과"
        elif seg_type == "tool_error":
            label = "도구 실패"
        elif seg_type in {"execution_error", "execution_timeout"}:
            label = "실패 이벤트"
        elif seg_type == "processor_start":
            label = "작업 시작"
        elif seg_type == "processor_end":
            label = "작업 종료"
        elif seg_type in {"pipeline_complete", "pipeline_end"}:
            label = "파이프라인 완료"
        elif seg_type == "node_complete":
            label = "노드 완료"
        elif seg_type == "progress":
            label = "진행 상태"
        else:
            label = seg_type

        name = str(segment.get("tool_name") or segment.get("name") or "").strip()
        summary = str(segment.get("summary") or "").strip()
        message = f"{label}: {name}" if name else label
        if summary:
            message = f"{message} ({truncate_text(summary, max_chars=140)})"

        highlights.append(message)
        if len(highlights) >= max_items:
            break
    return highlights


def build_trace_flow_markdown(*, highlights: list[str]) -> str:
    if not highlights:
        return ""
    lines = [f"step {idx}: {item}" for idx, item in enumerate(highlights, start=1)]
    return "\n".join(lines)


def build_progress_steps(*, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    progress_steps: list[dict[str, Any]] = []
    last_signature: tuple[str, str, str, str, int, int, str, str, str] | None = None
    seen_event_ids: set[str] = set()
    seen_call_signatures: set[tuple[str, str, str, int, int, str]] = set()

    for segment in segments:
        seg_type = str(segment.get("type") or "").strip().lower()
        if seg_type not in PROGRESS_TRACE_TYPES:
            continue

        event_id = str(segment.get("event_id") or segment.get("id") or "").strip()
        if event_id:
            if event_id in seen_event_ids:
                continue
            seen_event_ids.add(event_id)

        step_item: dict[str, Any] = {
            "type": seg_type,
            "label": PROGRESS_LABEL_BY_TYPE.get(seg_type, seg_type),
        }

        name = segment.get("tool_name") or segment.get("name")
        normalized_name = name.strip() if isinstance(name, str) and name.strip() else ""
        if normalized_name:
            step_item["name"] = normalized_name

        source_step = _coerce_positive_int(segment.get("step") or segment.get("current_step"))
        source_iteration = _coerce_positive_int(segment.get("llm_iteration") or segment.get("iteration"))
        step_item["step"] = source_step or (len(progress_steps) + 1)
        if source_iteration is not None:
            step_item["iteration"] = source_iteration

        tool_call_id = str(segment.get("tool_call_id") or "").strip()
        if tool_call_id:
            step_item["tool_call_id"] = tool_call_id
        parent_tool_call_id = str(segment.get("parent_tool_call_id") or segment.get("parent_call_id") or "").strip()
        if parent_tool_call_id:
            step_item["parent_tool_call_id"] = parent_tool_call_id
        recursion_id = str(segment.get("recursion_id") or "").strip()
        if recursion_id:
            step_item["recursion_id"] = recursion_id

        status = segment.get("status")
        normalized_status = str(status).strip() if status is not None else ""
        if not normalized_status:
            if seg_type in PROGRESS_FAIL_TYPES:
                normalized_status = "failed"
            elif seg_type in PROGRESS_DONE_TYPES:
                normalized_status = "done"
            else:
                normalized_status = "running"
        step_item["status"] = normalized_status

        summary = segment.get("summary")
        normalized_summary = truncate_text(summary.strip(), max_chars=160) if isinstance(summary, str) and summary.strip() else ""
        if normalized_summary:
            step_item["summary"] = normalized_summary

        if tool_call_id:
            call_signature = (
                seg_type,
                tool_call_id,
                normalized_status,
                source_iteration or 0,
                source_step or 0,
                normalized_summary,
            )
            if call_signature in seen_call_signatures:
                continue
            seen_call_signatures.add(call_signature)

        signature = (
            seg_type,
            normalized_name,
            normalized_status,
            normalized_summary,
            source_step or 0,
            source_iteration or 0,
            tool_call_id,
            parent_tool_call_id,
            recursion_id,
        )
        if signature == last_signature:
            continue

        progress_steps.append(step_item)
        last_signature = signature
        if len(progress_steps) >= PROGRESS_MAX_ITEMS:
            break

    return progress_steps


def build_progress_markdown(*, progress_steps: list[dict[str, Any]]) -> str:
    if not progress_steps:
        return ""

    lines: list[str] = []
    for step in progress_steps:
        step_no = step.get("step")
        label = str(step.get("label") or step.get("type") or "step").strip()
        name = str(step.get("name") or "").strip()
        status = str(step.get("status") or "").strip()
        summary = str(step.get("summary") or "").strip()

        head = f"{step_no}. **{label}**"
        if name:
            head = f"{head} `{name}`"
        if status:
            head = f"{head} ({status})"
        if summary:
            head = f"{head} - {summary}"
        lines.append(f"- {head}")

    return "\n".join(lines)


def normalize_dashboard_status(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"done", "completed", "success", "ok"}:
        return "done"
    if raw in {"failed", "error", "timeout", "interrupted", "cancelled", "canceled"}:
        return "failed"
    if raw in {"pending", "queued", "running", "in_progress"}:
        return "running"
    return raw or "running"


def extract_event_timestamp(segment: dict[str, Any]) -> str | None:
    for key in ("timestamp", "event_timestamp", "created_at", "updated_at"):
        value = segment.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _coerce_positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _infer_iteration_metrics(
    *,
    state: Any,
    merged_trace_segments: list[dict[str, Any]],
    progress_steps_count: int,
) -> tuple[int, int, int]:
    total_steps_raw = _coerce_positive_int(getattr(state, "total_steps", None))
    current_step_raw = _coerce_positive_int(getattr(state, "current_step", None))

    inferred_iterations: list[int] = []
    tool_call_count = 0
    for segment in merged_trace_segments:
        if not isinstance(segment, dict):
            continue

        seg_type = str(segment.get("type") or "").strip().lower()
        if seg_type in {"tool_call", "native_tool_call"}:
            tool_call_count += 1

        for key in ("llm_iteration", "iteration", "step", "current_step"):
            parsed = _coerce_positive_int(segment.get(key))
            if parsed is not None:
                inferred_iterations.append(parsed)

    run_cache = state.run_cache if isinstance(getattr(state, "run_cache", None), dict) else {}
    for key in ("llm_iteration", "iteration", "current_iteration", "current_step"):
        parsed = _coerce_positive_int(run_cache.get(key))
        if parsed is not None:
            inferred_iterations.append(parsed)

    for key in ("tool_call_count", "total_tool_calls", "tools_called"):
        parsed = _coerce_positive_int(run_cache.get(key))
        if parsed is not None:
            tool_call_count = max(tool_call_count, parsed)

    run_cache_tool_calls = run_cache.get("tool_calls")
    if isinstance(run_cache_tool_calls, list):
        tool_call_count = max(tool_call_count, len(run_cache_tool_calls))

    inferred_current = max(inferred_iterations) if inferred_iterations else 0
    current_iteration = current_step_raw or inferred_current or 1
    total_iterations = max(total_steps_raw or 0, inferred_current, progress_steps_count, current_iteration, 1)
    return current_iteration, total_iterations, tool_call_count


def build_orchestration_dashboard(
    *,
    state: Any,
    progress_steps: list[dict[str, Any]],
    merged_trace_segments: list[dict[str, Any]],
    wait_completed: bool,
    wait_if_processing: bool,
    cancel_requested: bool,
) -> dict[str, Any]:
    current_iteration, total_iterations, tool_call_count = _infer_iteration_metrics(
        state=state,
        merged_trace_segments=merged_trace_segments,
        progress_steps_count=len(progress_steps),
    )
    total_steps_raw = state.total_steps if isinstance(getattr(state, "total_steps", None), int) else 0
    current_step_raw = state.current_step if isinstance(getattr(state, "current_step", None), int) else 0
    total_steps = total_steps_raw if total_steps_raw > 0 else max(len(progress_steps), current_step_raw, total_iterations, 1)
    current_step = current_step_raw if current_step_raw > 0 else min(max(len(progress_steps), current_iteration), total_steps)

    if current_step <= 0:
        current_step = 1
    if total_steps <= 0:
        total_steps = 1
    if current_step > total_steps:
        total_steps = current_step

    tools: list[dict[str, Any]] = []
    tool_index_by_name: dict[str, int] = {}
    for step in progress_steps:
        tool_name = str(step.get("name") or "").strip()
        if not tool_name:
            continue
        status = normalize_dashboard_status(step.get("status"))
        seg_type = str(step.get("type") or "").strip().lower()
        idx = tool_index_by_name.get(tool_name)
        if idx is None:
            idx = len(tools)
            tool_index_by_name[tool_name] = idx
            tools.append({"tool": tool_name, "status": status, "calls": 0})
        tools[idx]["status"] = status
        if seg_type in {"tool_call", "native_tool_call"}:
            tools[idx]["calls"] = int(tools[idx].get("calls") or 0) + 1

    if not tools:
        fallback_tool = str(getattr(state, "current_node_id", "") or "").strip() or "orchestrator"
        fallback_status = normalize_dashboard_status(getattr(state, "status", "running"))
        tools.append({"tool": fallback_tool, "status": fallback_status, "calls": 1})

    for item in tools:
        if not isinstance(item.get("calls"), int) or int(item.get("calls")) <= 0:
            item["calls"] = 1

    last_event_timestamp = None
    for segment in reversed(merged_trace_segments):
        if not isinstance(segment, dict):
            continue
        candidate = extract_event_timestamp(segment)
        if candidate:
            last_event_timestamp = candidate
            break

    if last_event_timestamp is None:
        updated_at = getattr(state, "updated_at", None)
        if isinstance(updated_at, datetime):
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=UTC)
            last_event_timestamp = updated_at.isoformat().replace("+00:00", "Z")

    if last_event_timestamp is None:
        last_event_timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    compact_tools = ", ".join(
        f"{item['tool']}: {item['status']}" + (f" x{item['calls']}" if int(item.get("calls") or 0) > 1 else "")
        for item in tools
    )
    compact_dashboard = (
        f"Iteration {current_iteration} (Total {tool_call_count} tools called) "
        f"| step {current_step}/{total_steps} | tools [{compact_tools}] | last_event {last_event_timestamp}"
    )
    if cancel_requested:
        compact_dashboard = f"{compact_dashboard} | cancel_requested"
    elif wait_if_processing and not wait_completed:
        compact_dashboard = f"{compact_dashboard} | waiting"

    return {
        "tools": tools,
        "current_step": current_step,
        "total_steps": total_steps,
        "current_iteration": current_iteration,
        "total_iterations": total_iterations,
        "total_tool_calls": tool_call_count,
        "last_event_timestamp": last_event_timestamp,
        "cancel_requested": cancel_requested,
        "compact_dashboard": compact_dashboard,
    }


def build_progress_fallback_step(*, state: Any) -> dict[str, Any]:
    current_step = state.current_step if isinstance(getattr(state, "current_step", None), int) else 1
    if current_step <= 0:
        current_step = 1

    step_item: dict[str, Any] = {
        "step": current_step,
        "type": "progress",
        "label": "진행 상태",
        "status": str(getattr(state, "status", "running") or "running").strip().lower(),
    }

    node_id = getattr(state, "current_node_id", None)
    if isinstance(node_id, str) and node_id.strip():
        step_item["name"] = node_id.strip()

    total_steps = getattr(state, "total_steps", None)
    if isinstance(total_steps, int) and total_steps > 0:
        step_item["summary"] = f"{current_step}/{total_steps}"
    elif current_step > 0:
        step_item["summary"] = str(current_step)

    return step_item


def collect_worker_errors(*, state: Any, segments: list[dict[str, Any]], max_items: int = 20) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()

    def _append(item: dict[str, Any]) -> None:
        message = str(item.get("message") or "").strip()
        if not message:
            return
        signature = (
            str(item.get("type") or ""),
            str(item.get("tool_name") or ""),
            str(item.get("error_code") or ""),
            truncate_text(message, max_chars=180),
        )
        if signature not in seen:
            seen.add(signature)
            errors.append(item)

    state_error = state.error_info if isinstance(state.error_info, dict) else {}
    state_message = extract_error_text(state_error, max_chars=360)
    if state_message:
        _append(
            {
                "type": "execution_state_error",
                "message": state_message,
                "error_code": state_error.get("error_code") or state_error.get("code"),
                "reason": state_error.get("reason"),
                "reason_category": state_error.get("reason_category"),
            }
        )

    error_types = {"tool_error", "execution_error", "execution_timeout", "pipeline_interrupted"}
    for segment in segments:
        seg_type = str(segment.get("type") or "").strip().lower()
        if seg_type not in error_types and not any(segment.get(key) is not None for key in ("error", "error_message", "error_code")):
            continue

        message = extract_error_text(segment, max_chars=360) or str(segment.get("summary") or "").strip()
        _append(
            {
                "type": seg_type or "unknown",
                "tool_name": segment.get("tool_name"),
                "error_code": segment.get("error_code") or segment.get("code"),
                "message": message,
                "reason": segment.get("reason"),
                "reason_category": segment.get("reason_category"),
            }
        )
        if len(errors) >= max_items:
            break

    return errors


def collect_state_trace_segments(
    *,
    state: Any,
    include_trace_segments: bool,
    include_thinking_trace: bool,
    include_details: bool,
    include_low_signal: bool,
) -> list[dict[str, Any]]:
    run_cache = state.run_cache if isinstance(state.run_cache, dict) else {}
    return merge_trace_segments(
        collect_trace_segments_from_value(
            run_cache,
            include_trace_segments=include_trace_segments,
            include_thinking_trace=include_thinking_trace,
            include_details=include_details,
            include_low_signal=include_low_signal,
            source="state",
        ),
        collect_trace_segments_from_value(
            state.final_output,
            include_trace_segments=include_trace_segments,
            include_thinking_trace=include_thinking_trace,
            include_details=include_details,
            include_low_signal=include_low_signal,
            source="final_output",
        ),
    )


def _coerce_uuid_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _normalize_checkpoint_timestamp(value: Any) -> str | None:
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.isoformat().replace("+00:00", "Z")
    text = str(value or "").strip()
    return text or None


def _checkpoint_status_from_phase(phase: str) -> str:
    normalized = str(phase or "").strip().lower()
    if normalized in {"recursion_finished", "tool_call_post", "response_received", "tool_result", "completed"}:
        return "done"
    if normalized in {"hitl_required", "interrupted", "failed", "timeout"}:
        return "failed"
    return "running"


def _build_recovered_recursion_run_cache(
    *,
    execution_id: str,
    checkpoint_records: list[dict[str, Any]],
) -> dict[str, Any]:
    recovered_checkpoints: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    tool_events: list[dict[str, Any]] = []
    cognitive_segments: list[dict[str, Any]] = []
    progress_segments: list[dict[str, Any]] = []
    phases: list[str] = []
    latest_response_metadata: dict[str, Any] = {}
    latest_segment_context: dict[str, Any] = {}
    latest_ai_text = ""
    latest_text_accumulator: list[str] = []
    max_iteration = 0
    max_step = 0
    max_total_steps = 0

    for record in checkpoint_records:
        checkpoint_state = record.get("state") if isinstance(record.get("state"), dict) else {}
        if not checkpoint_state:
            continue

        phase = str(checkpoint_state.get("phase") or "checkpoint").strip() or "checkpoint"
        iteration = _coerce_positive_int(checkpoint_state.get("iteration")) or 0
        step = _coerce_positive_int(checkpoint_state.get("step")) or iteration
        total_steps = _coerce_positive_int(checkpoint_state.get("total_steps")) or 0
        recursion_id = _coerce_uuid_text(checkpoint_state.get("recursion_id"))
        timestamp = _normalize_checkpoint_timestamp(record.get("created_at") or checkpoint_state.get("created_at"))
        segment_context = checkpoint_state.get("segment_context") if isinstance(checkpoint_state.get("segment_context"), dict) else {}
        node_id = str(segment_context.get("node_id") or segment_context.get("current_node_id") or "").strip() or None
        ai_text = str(checkpoint_state.get("ai_text") or "").strip()
        text_accumulator = checkpoint_state.get("text_accumulator") if isinstance(checkpoint_state.get("text_accumulator"), list) else []

        max_iteration = max(max_iteration, iteration)
        max_step = max(max_step, step)
        max_total_steps = max(max_total_steps, total_steps)
        if phase not in phases:
            phases.append(phase)
        if ai_text:
            latest_ai_text = ai_text
        if text_accumulator:
            latest_text_accumulator = [str(item) for item in text_accumulator if str(item).strip()]
        if isinstance(checkpoint_state.get("response_metadata"), dict):
            latest_response_metadata = dict(checkpoint_state.get("response_metadata") or {})
        if segment_context:
            latest_segment_context = dict(segment_context)

        tool_calls.extend(item for item in checkpoint_state.get("tool_calls", []) if isinstance(item, dict))
        tool_events.extend(item for item in checkpoint_state.get("tool_events", []) if isinstance(item, dict))
        cognitive_segments.extend(item for item in checkpoint_state.get("cognitive_segments", []) if isinstance(item, dict))

        progress_segments.append(
            {
                "type": "progress",
                "step": step or iteration or 1,
                "iteration": iteration or step or 1,
                "current_step": step or iteration or 1,
                "status": _checkpoint_status_from_phase(phase),
                "summary": phase,
                "timestamp": timestamp,
                "recursion_id": recursion_id,
                "node_id": node_id,
                "source": "recursion_checkpoint",
            }
        )
        recovered_checkpoints.append(
            {
                "checkpoint_id": record.get("checkpoint_id"),
                "phase": phase,
                "iteration": iteration,
                "step": step,
                "total_steps": total_steps,
                "timestamp": timestamp,
                "recursion_id": recursion_id,
            }
        )

    if not recovered_checkpoints:
        return {}

    current_iteration = max_iteration or max_step or 1
    current_step = max_step or current_iteration
    total_steps = max(max_total_steps, current_step, current_iteration, 1)

    return {
        "tool_calls": tool_calls,
        "tool_events": tool_events,
        "cognitive_segments": cognitive_segments,
        "progress_segments": progress_segments,
        "current_iteration": current_iteration,
        "llm_iteration": current_iteration,
        "current_step": current_step,
        "total_steps": total_steps,
        "response_metadata": latest_response_metadata,
        "segment_context": latest_segment_context,
        "ai_text": latest_ai_text,
        "text_accumulator": latest_text_accumulator,
        "recursion_trace_recovery": {
            "source": "recursion_checkpoint_store",
            "execution_id": execution_id,
            "checkpoint_count": len(recovered_checkpoints),
            "phases": phases,
            "checkpoints": recovered_checkpoints,
        },
    }


async def recover_state_observability_from_recursion_checkpoints(
    *,
    state: Any,
    db: Any,
    user_id: Any,
) -> Any:
    if state is None:
        return state

    if str(getattr(state, "status", "")) not in _RECOVERABLE_RECURSION_STATUSES:
        return state

    existing_segments = collect_state_trace_segments(
        state=state,
        include_trace_segments=True,
        include_thinking_trace=False,
        include_details=False,
        include_low_signal=True,
    )
    has_existing_trace_evidence = any(
        str(segment.get("type") or "").strip().lower()
        in (TRACE_SEGMENT_TYPES | PROGRESS_TRACE_TYPES | {"pipeline_interrupted", "execution_error", "execution_timeout"})
        for segment in existing_segments
        if isinstance(segment, dict)
    )
    if has_existing_trace_evidence:
        return state

    session_id = _coerce_uuid_text(getattr(state, "session_id", None))
    execution_id = _coerce_uuid_text(getattr(state, "execution_id", None))
    ai_instance_id = _coerce_uuid_text(getattr(state, "ai_instance_id", None))
    user_id_text = _coerce_uuid_text(user_id)
    if session_id is None or execution_id is None:
        return state

    try:
        store = get_recursion_checkpoint_store(db=db)
        checkpoint_records = await store.list_by_session(session_id, user_id=user_id_text)
    except Exception:
        return state

    matching_records: list[dict[str, Any]] = []
    for record in checkpoint_records:
        if not isinstance(record, dict):
            continue
        if _coerce_uuid_text(record.get("session_id")) != session_id:
            continue
        if user_id_text and _coerce_uuid_text(record.get("user_id")) != user_id_text:
            continue
        if ai_instance_id and _coerce_uuid_text(record.get("ai_instance_id")) not in {None, ai_instance_id}:
            continue
        checkpoint_state = record.get("state") if isinstance(record.get("state"), dict) else {}
        if _coerce_uuid_text(checkpoint_state.get("execution_id")) != execution_id:
            continue
        matching_records.append(record)

    if not matching_records:
        return state

    matching_records.sort(key=lambda item: _normalize_checkpoint_timestamp(item.get("created_at")) or "")
    recovered_run_cache = _build_recovered_recursion_run_cache(
        execution_id=execution_id,
        checkpoint_records=matching_records,
    )
    if not recovered_run_cache:
        return state

    base_run_cache = state.run_cache if isinstance(getattr(state, "run_cache", None), dict) else {}
    merged_run_cache = dict(base_run_cache)
    merged_run_cache.update(recovered_run_cache)
    return _DelegationObservabilityState(state, run_cache=merged_run_cache)


async def collect_live_trace_segments(
    *,
    ticket_id: UUID,
    timeout_seconds: float | None,
    include_thinking_trace: bool,
    include_details: bool,
    include_low_signal: bool,
    max_events: int,
    logger: Any,
) -> list[dict[str, Any]]:
    if timeout_seconds is not None and timeout_seconds <= 0:
        return []

    safe_max_events = max(1, min(int(max_events), MAX_TRACE_LIMIT))
    collected: list[dict[str, Any]] = []
    bus = get_event_bus()
    try:
        async with bus:
            subscribe_timeout = None if timeout_seconds is None else float(timeout_seconds)
            async for event in bus.subscribe(str(ticket_id), timeout=subscribe_timeout):
                normalized = normalize_event_envelope(event, default_execution_id=str(ticket_id)) or event
                segment = build_trace_segment_from_event(
                    normalized,
                    include_thinking_trace=include_thinking_trace,
                    include_details=include_details,
                    include_low_signal=include_low_signal,
                    source="stream",
                )
                if segment is None:
                    continue
                collected.append(segment)
                if len(collected) >= safe_max_events:
                    break
    except Exception as exc:
        logger.debug("[AgentDelegate] live trace collection skipped for %s: %s", ticket_id, exc)

    return merge_trace_segments(collected)


def build_observability_bundle(
    *,
    state: Any,
    wait_completed: bool,
    wait_if_processing: bool,
    cancel_requested: bool,
    include_trace_segments: bool,
    include_thinking_trace: bool,
    include_trace_details: bool,
    include_low_signal: bool,
    include_orchestration_dashboard: bool,
    include_progress_details: bool,
    trace_cursor: int,
    trace_limit: int,
    live_trace_segments: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    live_segments = live_trace_segments or []

    # Single tree walk: collect with details at the maximum level needed.
    # Summary-derived analytics (highlights, progress, errors, dashboard)
    # use only segment metadata (type, tool_name, status, summary),
    # so the extra `data` field is harmless and avoids a duplicate
    # O(n * depth) traversal of run_cache + final_output.
    need_details = include_trace_segments and include_trace_details
    collected_segments = collect_state_trace_segments(
        state=state,
        include_trace_segments=True,
        include_thinking_trace=include_thinking_trace,
        include_details=need_details,
        include_low_signal=include_low_signal,
    )
    merged_segments = dedupe_trace_segments(merge_trace_segments(collected_segments, live_segments))

    trace_highlights = build_trace_highlights(segments=merged_segments)
    flow_markdown = build_trace_flow_markdown(highlights=trace_highlights)

    progress_steps = build_progress_steps(segments=merged_segments)
    if not progress_steps:
        progress_steps = [build_progress_fallback_step(state=state)]

    dashboard = build_orchestration_dashboard(
        state=state,
        progress_steps=progress_steps,
        merged_trace_segments=merged_segments,
        wait_completed=wait_completed,
        wait_if_processing=wait_if_processing,
        cancel_requested=cancel_requested,
    )

    worker_errors = collect_worker_errors(state=state, segments=merged_segments)
    progress_payload: dict[str, Any] = {
        "current_step": dashboard.get("current_step"),
        "total_steps": dashboard.get("total_steps"),
        "current_iteration": dashboard.get("current_iteration"),
        "total_iterations": dashboard.get("total_iterations"),
        "total_tool_calls": dashboard.get("total_tool_calls"),
        "last_event_timestamp": dashboard.get("last_event_timestamp"),
        "cancel_requested": dashboard.get("cancel_requested"),
        "status_summary": dashboard.get("compact_dashboard"),
    }
    if include_progress_details:
        progress_payload["steps"] = progress_steps
        progress_payload["markdown"] = build_progress_markdown(progress_steps=progress_steps)

    bundle: dict[str, Any] = {
        "progress": progress_payload,
        "had_worker_errors": bool(worker_errors),
        "worker_error_count": len(worker_errors),
    }
    if trace_highlights:
        bundle["trace_highlights"] = trace_highlights
    if include_orchestration_dashboard:
        bundle["orchestration_dashboard"] = dashboard
    if include_progress_details and flow_markdown:
        bundle["flow_markdown"] = flow_markdown
    if worker_errors:
        bundle["worker_errors"] = worker_errors

    if include_trace_segments:
        paged_segments, trace_page_meta = paginate_trace_segments(
            merged_segments,
            trace_cursor=trace_cursor,
            trace_limit=trace_limit,
        )
        bundle["trace_segments"] = paged_segments
        bundle.update(trace_page_meta)
        bundle["trace_summary"] = build_trace_summary(
            segments=merged_segments,
            returned_count=len(paged_segments),
            live_count=len(live_segments),
        )
        if live_segments:
            bundle["live_trace_segments"] = live_segments

    return bundle, worker_errors
