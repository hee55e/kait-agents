"""Shared orchestrator stream event classification helpers (conversation SSOT)."""

from __future__ import annotations

import logging
import time
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.observability import (
    emit_execution_trace,
    performance_budget_trace_fields,
    record_performance_budget_probe,
)
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.sse_helper import sse

_STREAM_HANDLER_CONTROL_KEY = "_stream_handler_control"
_STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH = "drop_passthrough"
_STREAMING_DELIVERY_BUDGET_NAME = "streaming_delivery_efficiency"
_TEXT_STREAM_EVENT_TYPES = frozenset({"llm_token", "intermediate_token", "content", "content_chunk", "final_chunk"})
_TERMINAL_STREAM_EVENT_TYPES = frozenset({"pipeline_end", "pipeline_interrupted"})
# Live fragment-boundary signal. The final-save path splits the turn into segments joined with
# "\n\n"; the live client (Studio/aria) reconstructs those breaks solely from `new_paragraph`
# events. Emit one whenever the main text lane switches producer (node/step) mid-turn so live
# markdown does not collapse into one jammed block. Mirrors the payload recursion already emits.
#
# Each emission MUST carry a unique `id`: an id-less constant payload hashes to a single
# `legacy_<sha1>` identity (ensure_stream_event_identity), so the client's per-session event
# dedup drops every new_paragraph after the first in the session as a replay — collapsing live
# markdown for all later multi-fragment turns until history reconciliation. A fresh id per emit
# makes it an already-identified event that skips the sha1 stamping and dedups distinctly.
def _build_new_paragraph_event() -> str:
    return safe_json_dumps({"event": "new_paragraph", "data": {}, "id": f"np_{uuid4().hex}"})
_SLOW_PROCESS_EVENT_SAMPLE_LIMIT = 8
_PROCESS_EVENT_SLOW_TRACE_THRESHOLD_MS = 250.0
_ACTIVE_DELIVERY_ITERATOR_LOCK = threading.Lock()
_ACTIVE_DELIVERY_ITERATOR_COUNT = 0
_ORCHESTRATOR_EVENT_LOOP_OPERATION = "orchestrator_event_loop"
_PROCESS_EVENT_DOMINANT_SHARE = 0.5
_CLUSTERED_LATENCY_WARNING_OPERATIONS = frozenset(
    {
        f"{_ORCHESTRATOR_EVENT_LOOP_OPERATION}.process_event",
        f"{_ORCHESTRATOR_EVENT_LOOP_OPERATION}.cognitive_snapshot_payload",
        f"{_ORCHESTRATOR_EVENT_LOOP_OPERATION}.active_stream_contention",
        f"{_ORCHESTRATOR_EVENT_LOOP_OPERATION}.local_classification",
    }
)

logger = logging.getLogger(__name__)


def _increment_active_delivery_iterators() -> int:
    global _ACTIVE_DELIVERY_ITERATOR_COUNT
    with _ACTIVE_DELIVERY_ITERATOR_LOCK:
        _ACTIVE_DELIVERY_ITERATOR_COUNT += 1
        return _ACTIVE_DELIVERY_ITERATOR_COUNT


def _decrement_active_delivery_iterators() -> int:
    global _ACTIVE_DELIVERY_ITERATOR_COUNT
    with _ACTIVE_DELIVERY_ITERATOR_LOCK:
        _ACTIVE_DELIVERY_ITERATOR_COUNT = max(0, _ACTIVE_DELIVERY_ITERATOR_COUNT - 1)
        return _ACTIVE_DELIVERY_ITERATOR_COUNT


def _get_active_delivery_iterator_count() -> int:
    with _ACTIVE_DELIVERY_ITERATOR_LOCK:
        return _ACTIVE_DELIVERY_ITERATOR_COUNT


def _get_active_conversation_stream_count() -> int | None:
    try:
        from kait_os_main.services.conversation.interaction import get_active_conversation_stream_count

        return int(get_active_conversation_stream_count())
    except Exception:
        return None



def _round_ms(value: float) -> float:
    return round(max(0.0, float(value)), 3)


def _safe_share(part: float, whole: float) -> float:
    if whole <= 0:
        return 0.0
    return round(max(0.0, float(part)) / float(whole), 6)

def _event_type_key(event_type: Any) -> str:
    value = str(event_type or "unknown").strip()
    return value or "unknown"


def _rounded_ms_map(values: dict[str, float]) -> dict[str, float]:
    return {key: _round_ms(value) for key, value in sorted(values.items())}

class _StreamDeliveryStats:
    def __init__(self, *, started_at: float, active_stream_count_at_start: int) -> None:
        self.started_at = started_at
        self.active_stream_count_at_start = active_stream_count_at_start
        self.max_active_stream_count = active_stream_count_at_start
        self.event_count = 0
        self.emitted_event_count = 0
        self.passthrough_count = 0
        self.non_terminal_count = 0
        self.terminal_count = 0
        self.cognitive_snapshot_count = 0
        self.cognitive_snapshot_payload_bytes = 0
        self.duplicate_snapshot_dropped = 0
        self.token_chars_total = 0
        self.first_chunk_ms: int | None = None
        self.local_overhead_ms_total = 0.0
        self.process_event_ms_total = 0.0
        self.process_event_ms_by_event_type: dict[str, float] = {}
        self.process_event_count_by_event_type: dict[str, int] = {}
        self.process_event_max_ms = 0.0
        self.process_event_slowest_event_type: str | None = None
        self.slow_process_event_samples: list[dict[str, Any]] = []
        self.process_event_text_token_ms_total = 0.0
        self.process_event_cognitive_ms_total = 0.0
        self.process_event_terminal_ms_total = 0.0
        self.process_event_other_ms_total = 0.0
        self.max_events_per_chunk = 0

    def observe_raw(self, summary: dict[str, Any]) -> None:
        self.max_active_stream_count = max(self.max_active_stream_count, _get_active_delivery_iterator_count())
        self.event_count += 1
        if self.first_chunk_ms is None:
            self.first_chunk_ms = int((time.perf_counter() - self.started_at) * 1000)
        token_chars = summary.get("token_chars")
        if isinstance(token_chars, int) and token_chars > 0:
            self.token_chars_total += token_chars
        if summary.get("event_type") == "cognitive_segments_update":
            self.cognitive_snapshot_count += 1
            raw_length = summary.get("raw_length")
            if isinstance(raw_length, int) and raw_length > 0:
                self.cognitive_snapshot_payload_bytes += raw_length

    def observe_process_event(
        self,
        *,
        event_index: int,
        summary: dict[str, Any],
        duration_ms: float,
    ) -> dict[str, Any] | None:
        resolved_duration_ms = max(0.0, duration_ms)
        event_type = _event_type_key(summary.get("event_type"))
        self.process_event_ms_total += resolved_duration_ms
        self.process_event_ms_by_event_type[event_type] = (
            self.process_event_ms_by_event_type.get(event_type, 0.0) + resolved_duration_ms
        )
        self.process_event_count_by_event_type[event_type] = (
            self.process_event_count_by_event_type.get(event_type, 0) + 1
        )
        if event_type in _TEXT_STREAM_EVENT_TYPES:
            self.process_event_text_token_ms_total += resolved_duration_ms
        elif event_type == "cognitive_segments_update":
            self.process_event_cognitive_ms_total += resolved_duration_ms
        elif event_type in _TERMINAL_STREAM_EVENT_TYPES:
            self.process_event_terminal_ms_total += resolved_duration_ms
        else:
            self.process_event_other_ms_total += resolved_duration_ms
        if resolved_duration_ms >= self.process_event_max_ms:
            self.process_event_max_ms = resolved_duration_ms
            self.process_event_slowest_event_type = event_type
        if resolved_duration_ms < _PROCESS_EVENT_SLOW_TRACE_THRESHOLD_MS:
            return None
        sample = {
            "event_index": event_index,
            "event_type": event_type,
            "duration_ms": _round_ms(resolved_duration_ms),
            "raw_length": summary.get("raw_length"),
            "data_keys": summary.get("data_keys"),
            "token_chars": summary.get("token_chars"),
            "active_stream_count": _get_active_delivery_iterator_count(),
            "conversation_active_stream_count": _get_active_conversation_stream_count(),
        }
        if len(self.slow_process_event_samples) < _SLOW_PROCESS_EVENT_SAMPLE_LIMIT:
            self.slow_process_event_samples.append(dict(sample))
        return sample

    def observe_emit(self, *, kind: str, emitted_count: int, local_started_at: float) -> None:
        self.emitted_event_count += max(0, emitted_count)
        self.max_events_per_chunk = max(self.max_events_per_chunk, max(0, emitted_count))
        self.local_overhead_ms_total += max(0.0, (time.perf_counter() - local_started_at) * 1000)
        if kind == "passthrough":
            self.passthrough_count += 1
        elif kind == "cognitive_segments_update":
            self.non_terminal_count += 1
        elif kind == "terminal":
            self.terminal_count += 1
        elif kind == "non_terminal":
            self.non_terminal_count += 1

    def observe_drop(self, *, event_type: Any, local_started_at: float) -> None:
        if event_type == "cognitive_segments_update":
            self.duplicate_snapshot_dropped += 1
        self.local_overhead_ms_total += max(0.0, (time.perf_counter() - local_started_at) * 1000)

    def build_latency_breakdown(self, *, duration_ms: float) -> dict[str, Any]:
        local_overhead_ms_total = max(0.0, self.local_overhead_ms_total)
        process_event_ms_total = max(0.0, self.process_event_ms_total)
        local_non_process_overhead_ms_total = max(0.0, local_overhead_ms_total - process_event_ms_total)
        stream_wall_wait_ms_total = max(0.0, duration_ms - local_overhead_ms_total)
        process_share = _safe_share(process_event_ms_total, local_overhead_ms_total)
        non_process_share = _safe_share(local_non_process_overhead_ms_total, local_overhead_ms_total)
        if self.event_count <= 0:
            cluster = "idle_no_events"
            cluster_duration_ms = 0.0
            reason = "stream finished without source events"
        elif process_share >= _PROCESS_EVENT_DOMINANT_SHARE and process_event_ms_total >= local_non_process_overhead_ms_total:
            cluster = "process_event"
            cluster_duration_ms = process_event_ms_total
            reason = "stream handler process_event dominates local delivery overhead"
        elif self.cognitive_snapshot_count and self.cognitive_snapshot_payload_bytes:
            cluster = "cognitive_snapshot_payload"
            cluster_duration_ms = local_non_process_overhead_ms_total or local_overhead_ms_total
            reason = "cognitive snapshot parsing/classification payload dominates non-process overhead"
        elif self.max_active_stream_count > 1:
            cluster = "active_stream_contention"
            cluster_duration_ms = local_non_process_overhead_ms_total or local_overhead_ms_total
            reason = "multiple concurrent delivery iterators were active during local overhead accumulation"
        else:
            cluster = "local_classification"
            cluster_duration_ms = local_non_process_overhead_ms_total or local_overhead_ms_total
            reason = "local SSE parsing/classification overhead dominates outside process_event"
        return {
            "latency_cluster": cluster,
            "latency_cluster_operation": f"{_ORCHESTRATOR_EVENT_LOOP_OPERATION}.{cluster}",
            "latency_cluster_reason": reason,
            "latency_cluster_duration_ms": _round_ms(cluster_duration_ms),
            "local_non_process_overhead_ms_total": _round_ms(local_non_process_overhead_ms_total),
            "backend_local_non_process_overhead_ms_total": _round_ms(local_non_process_overhead_ms_total),
            "stream_wall_wait_ms_total": _round_ms(stream_wall_wait_ms_total),
            "backend_stream_wall_wait_ms_total": _round_ms(stream_wall_wait_ms_total),
            "process_event_share_of_local_overhead": process_share,
            "local_non_process_share_of_local_overhead": non_process_share,
            "local_overhead_share_of_stream_duration": _safe_share(local_overhead_ms_total, duration_ms),
        }

    def build_trace_fields(self, *, status: str) -> dict[str, Any]:
        duration_ms = max(0.0, (time.perf_counter() - self.started_at) * 1000)
        avg_events = (self.emitted_event_count / self.event_count) if self.event_count else 0.0
        avg_process_ms = (self.process_event_ms_total / self.event_count) if self.event_count else 0.0
        latency_breakdown = self.build_latency_breakdown(duration_ms=duration_ms)
        return {
            **performance_budget_trace_fields(_STREAMING_DELIVERY_BUDGET_NAME),
            "status": status,
            "operation": _ORCHESTRATOR_EVENT_LOOP_OPERATION,
            "active_stream_count": self.max_active_stream_count,
            "active_stream_count_at_start": self.active_stream_count_at_start,
            "max_active_stream_count": self.max_active_stream_count,
            "conversation_active_stream_count": _get_active_conversation_stream_count(),
            "chunk_count": self.event_count,
            "emitted_event_count": self.emitted_event_count,
            "token_chars_total": self.token_chars_total,
            "first_chunk_ms": self.first_chunk_ms,
            "duration_ms": _round_ms(duration_ms),
            "local_overhead_ms_total": _round_ms(self.local_overhead_ms_total),
            "backend_delivery_local_overhead_ms_total": _round_ms(self.local_overhead_ms_total),
            "process_event_ms_total": _round_ms(self.process_event_ms_total),
            "backend_process_event_ms_total": _round_ms(self.process_event_ms_total),
            "process_event_ms_by_event_type": _rounded_ms_map(self.process_event_ms_by_event_type),
            "process_event_count_by_event_type": dict(sorted(self.process_event_count_by_event_type.items())),
            "process_event_max_ms": _round_ms(self.process_event_max_ms),
            "process_event_slowest_event_type": self.process_event_slowest_event_type,
            "slow_process_event_samples": [dict(sample) for sample in self.slow_process_event_samples],
            "process_event_text_token_ms_total": _round_ms(self.process_event_text_token_ms_total),
            "process_event_cognitive_ms_total": _round_ms(self.process_event_cognitive_ms_total),
            "process_event_terminal_ms_total": _round_ms(self.process_event_terminal_ms_total),
            "process_event_other_ms_total": _round_ms(self.process_event_other_ms_total),
            "backend_process_event_text_token_ms_total": _round_ms(self.process_event_text_token_ms_total),
            "backend_process_event_cognitive_ms_total": _round_ms(self.process_event_cognitive_ms_total),
            "backend_process_event_terminal_ms_total": _round_ms(self.process_event_terminal_ms_total),
            "backend_process_event_other_ms_total": _round_ms(self.process_event_other_ms_total),
            "avg_process_event_ms": round(avg_process_ms, 6),
            "avg_events_per_chunk": round(avg_events, 6),
            "max_events_per_chunk": self.max_events_per_chunk,
            "passthrough_count": self.passthrough_count,
            "non_terminal_count": self.non_terminal_count,
            "terminal_count": self.terminal_count,
            "cognitive_snapshot_count": self.cognitive_snapshot_count,
            "cognitive_snapshot_payload_bytes": self.cognitive_snapshot_payload_bytes,
            "duplicate_snapshot_dropped": self.duplicate_snapshot_dropped,
            **latency_breakdown,
        }


def _extract_token_chars(event_type: Any, data: Any) -> int:
    if event_type not in _TEXT_STREAM_EVENT_TYPES or not isinstance(data, dict):
        return 0
    candidates = [
        data.get("content"),
        data.get("token"),
    ]
    delta = data.get("delta")
    if isinstance(delta, dict):
        candidates.append(delta.get("text"))
    for candidate in candidates:
        if isinstance(candidate, str):
            return len(candidate)
    return 0


def _text_fragment_text(data: dict[str, Any]) -> str:
    content = data.get("content")
    if isinstance(content, str) and content:
        return content
    delta = data.get("delta")
    if isinstance(delta, dict):
        delta_text = delta.get("text")
        if isinstance(delta_text, str) and delta_text:
            return delta_text
    token = data.get("token")
    return token if isinstance(token, str) and token else ""


def _resolve_boundary_new_paragraph(parsed_event: Any, state: dict[str, Any]) -> str | None:
    """Return a synthetic ``new_paragraph`` payload when the main text lane switches to a new
    producer mid-turn, else ``None``.

    A "producer" is identified by ``(node_id, step)``. Consecutive deltas of one response share
    it; a graph node transition or a fresh recursion step changes it. The final-save path splits
    exactly on those boundaries and rejoins with ``"\\n\\n"``, so without a matching live signal
    the client concatenates two fragments with no separator and the markdown collapses. Real
    ``new_paragraph`` events (already emitted for tool/continuation boundaries) suppress a
    duplicate here, so this only fills the gaps they miss.
    """
    if not isinstance(parsed_event, dict):
        return None
    event_type = parsed_event.get("event")
    if event_type == "new_paragraph":
        # A real boundary signal already covers the current gap; don't double it.
        state["boundary_signaled_since_text"] = True
        return None
    if event_type not in _TEXT_STREAM_EVENT_TYPES:
        return None
    data = parsed_event.get("data")
    if not isinstance(data, dict):
        return None
    if data.get("group_id"):
        # Parallel-lane token: rendered in its own slot, not concatenated into the main text
        # lane, so it neither needs nor may trigger a main-lane paragraph break.
        return None
    if not _text_fragment_text(data):
        # Empty token: does not open a fragment, so it neither triggers nor resets a boundary.
        return None
    owner = (str(data.get("node_id") or ""), data.get("step"))
    inject = (
        _build_new_paragraph_event()
        if (
            state.get("emitted_any_text")
            and owner != state.get("last_text_owner")
            and not state.get("boundary_signaled_since_text")
        )
        else None
    )
    state["last_text_owner"] = owner
    state["emitted_any_text"] = True
    state["boundary_signaled_since_text"] = False
    return inject


def _summarize_stream_event(event_data: Any) -> tuple[dict[str, Any], dict[str, object] | None]:
    if isinstance(event_data, str):
        parsed = sse.parse_event_data(event_data)
        if isinstance(parsed, dict):
            data = parsed.get("data")
            summary = {
                "event_type": parsed.get("event"),
                "data_keys": sorted(data.keys()) if isinstance(data, dict) else None,
                "raw_length": len(event_data),
                "token_chars": _extract_token_chars(parsed.get("event"), data),
            }
            return summary, parsed
        return {"event_type": "raw_string", "raw_length": len(event_data)}, None
    if isinstance(event_data, dict):
        data = event_data.get("data")
        return {
            "event_type": event_data.get("event"),
            "data_keys": sorted(data.keys()) if isinstance(data, dict) else None,
            "python_type": "dict",
            "token_chars": _extract_token_chars(event_data.get("event"), data),
        }, event_data
    return {"event_type": "unknown", "python_type": type(event_data).__name__}, None



def _should_emit_clustered_performance_probe(operation: Any) -> bool:
    return str(operation) in _CLUSTERED_LATENCY_WARNING_OPERATIONS

async def iterate_processed_orchestrator_events(
    *,
    stream_events: AsyncIterator[Any],
    process_event: Callable[[Any], Awaitable[Any]],
    log: Any,
) -> AsyncIterator[dict[str, Any]]:
    """
    Normalize orchestrator stream into classified events.

    Yields dict payload:
      - kind: passthrough | cognitive_segments_update | terminal | non_terminal
      - event_data: raw SSE event
      - processed: processed payload (dict) when available
    """

    event_index = 0
    terminal_status = "completed"
    active_stream_count = _increment_active_delivery_iterators()
    stats = _StreamDeliveryStats(started_at=time.perf_counter(), active_stream_count_at_start=active_stream_count)
    boundary_state: dict[str, Any] = {
        "last_text_owner": None,
        "emitted_any_text": False,
        "boundary_signaled_since_text": False,
    }
    try:
        async for event_data in stream_events:
            event_index += 1
            local_started_at = time.perf_counter()
            raw_summary, parsed_event = _summarize_stream_event(event_data)
            stats.observe_raw(raw_summary)
            process_input = parsed_event if parsed_event is not None else event_data

            # Fill missing live paragraph boundaries: when the main text lane switches producer
            # (graph node / recursion step) without a `new_paragraph` of its own, inject one so the
            # client renders the same break the final-save "\n\n" segment join produces. Feed it
            # through process_event too, so the accumulator closes its open segment (keeping any
            # cognitive_segments snapshot consistent). Best-effort: never break the stream on it.
            boundary_event = _resolve_boundary_new_paragraph(parsed_event, boundary_state)
            if boundary_event is not None:
                try:
                    await process_event(boundary_event)
                except Exception as boundary_exc:  # noqa: BLE001 - boundary signal is advisory
                    logger.debug("[OrchestratorEventLoop] boundary new_paragraph process skipped: %s", boundary_exc)
                stats.observe_emit(kind="passthrough", emitted_count=1, local_started_at=local_started_at)
                yield {"kind": "passthrough", "event_data": boundary_event}

            try:
                process_started_at = time.perf_counter()
                processed = await process_event(process_input)
                process_duration_ms = (time.perf_counter() - process_started_at) * 1000
                slow_process_event_sample = stats.observe_process_event(
                    event_index=event_index,
                    summary=raw_summary,
                    duration_ms=process_duration_ms,
                )
                if slow_process_event_sample is not None:
                    emit_execution_trace(
                        "conversation.orchestrator_event.process_event_slow",
                        status="warning",
                        **slow_process_event_sample,
                    )
            except Exception as exc:
                terminal_status = "error"
                emit_execution_trace(
                    "conversation.orchestrator_event.process_exception",
                    status="error",
                    event_index=event_index,
                    event_type=raw_summary.get("event_type"),
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                raise

            if (
                isinstance(processed, dict)
                and processed.get(_STREAM_HANDLER_CONTROL_KEY) == _STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH
            ):
                stats.observe_drop(event_type=raw_summary.get("event_type"), local_started_at=local_started_at)
                continue

            if not processed and raw_summary.get("event_type") == "cognitive_segments_update":
                stats.observe_drop(event_type=raw_summary.get("event_type"), local_started_at=local_started_at)
                continue

            if not processed:
                stats.observe_emit(kind="passthrough", emitted_count=1, local_started_at=local_started_at)
                yield {"kind": "passthrough", "event_data": event_data}
                continue

            if not isinstance(processed, dict):
                log.warning(f"[ConversationService] processed is not dict: {type(processed)}")
                stats.observe_drop(event_type=raw_summary.get("event_type"), local_started_at=local_started_at)
                emit_execution_trace(
                    "conversation.orchestrator_event.classified",
                    status="warning",
                    event_index=event_index,
                    event_type=raw_summary.get("event_type"),
                    stream_kind="invalid_processed_shape",
                    processed_type=type(processed).__name__,
                )
                continue

            event_type = processed.get("event")
            if event_type == "cognitive_segments_update":
                stats.observe_emit(
                    kind="cognitive_segments_update",
                    emitted_count=1,
                    local_started_at=local_started_at,
                )
                yield {
                    "kind": "cognitive_segments_update",
                    "event_data": event_data,
                    "processed": processed,
                }
                continue
            if event_type in ("pipeline_end", "pipeline_interrupted"):
                stats.observe_emit(kind="terminal", emitted_count=1, local_started_at=local_started_at)
                emit_execution_trace(
                    "conversation.orchestrator_event.classified",
                    status="terminal",
                    event_index=event_index,
                    event_type=event_type,
                    stream_kind="terminal",
                )
                yield {
                    "kind": "terminal",
                    "event_data": event_data,
                    "processed": processed,
                }
                continue
            stats.observe_emit(kind="non_terminal", emitted_count=1, local_started_at=local_started_at)
            yield {
                "kind": "non_terminal",
                "event_data": event_data,
                "processed": processed,
            }
    except Exception:
        terminal_status = "error"
        raise
    finally:
        _decrement_active_delivery_iterators()
        trace_fields = stats.build_trace_fields(status=terminal_status)
        emit_execution_trace(
            "conversation.orchestrator_event.delivery_summary",
            **trace_fields,
        )
        if _should_emit_clustered_performance_probe(trace_fields["latency_cluster_operation"]):
            budget_extra_fields = dict(trace_fields)
            stream_duration_ms = budget_extra_fields.pop("duration_ms", None)
            budget_extra_fields.pop("status", None)
            budget_extra_fields.pop("operation", None)
            if stream_duration_ms is not None:
                budget_extra_fields["stream_duration_ms"] = stream_duration_ms
            record_performance_budget_probe(
                logger,
                budget_name=_STREAMING_DELIVERY_BUDGET_NAME,
                phase="streaming_delivery",
                operation=str(trace_fields["latency_cluster_operation"]),
                duration_ms=trace_fields["local_overhead_ms_total"],
                extra_fields=budget_extra_fields,
            )


__all__ = ["iterate_processed_orchestrator_events"]
