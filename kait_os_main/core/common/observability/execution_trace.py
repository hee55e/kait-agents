"""Run-scoped structured execution trace writer.

This module is intentionally independent from regular logger levels.  The
Start-KAIT launcher provides file paths through environment variables, and
high-value runtime boundaries append compact JSONL facts that make an
intermittent stream cutoff reconstructable after the fact.

Design constraints:
- never raise from observability paths;
- no prompt/content/token bodies, only sizes/counters/IDs/statuses;
- keep writes append-only and line-delimited for tailing while the engine runs;
- write each event to one physical run-scoped stream; the legacy file env is fallback-only;
- preserve existing logger/problem-trace behavior as a separate channel.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import math
import os
import queue
import re
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Iterator
from uuid import uuid4

from kait_os_main.core.common.events import get_event_trace_context
from kait_os_main.core.common.observability.jsonl_writer import append_jsonl_records, close_jsonl_appender, jsonl_process_lock
from kait_os_main.core.common.payload_sanitizer import is_sensitive_payload_key

_TRACE_FILE_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_FILE"
_TRACE_RUN_FILE_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE"
_TRACE_ENABLED_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_ENABLED"
_TRACE_MAX_FILE_BYTES_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_MAX_FILE_BYTES"
_TRACE_MAX_FILE_BYTES_DEFAULT = 256 * 1024 * 1024
_TRACE_MAX_SEGMENTS_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_MAX_SEGMENTS"
_TRACE_LOCK_TIMEOUT_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_LOCK_TIMEOUT_SEC"
_TRACE_LOCK_TIMEOUT_DEFAULT_SEC = 1.0
_TRACE_SEGMENTED_RUN_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_SEGMENTED_RUN"
_TRACE_MAX_SEGMENTS_DEFAULT = 4
_TRACE_SEGMENT_SUFFIX = re.compile(r"\.segment-([0-9]{4,})\.jsonl$")
_MAX_STRING_LENGTH = 1000
_MAX_LIST_ITEMS = 24
_MAX_DICT_ITEMS = 64
_THREAD_LOCK = threading.Lock()
_ADMISSION_LOCK = threading.Lock()
_CLOSING = False
_HEALTH_LOCK = threading.Lock()
_CAPPED_FILES: set[str] = set()
_HEALTH_COUNTS = {
    "queue_dropped": 0,
    "io_failed": 0,
    "lock_timed_out": 0,
    # Segmented append nests two process locks: the outer ``.segments``
    # maintenance lock and the inner per-segment data lock. Both drop the whole
    # batch, so the aggregate above stays authoritative for loss accounting while
    # these two attribute WHICH lock timed out (previously indistinguishable).
    "lock_timed_out_segments": 0,
    "lock_timed_out_data": 0,
    "shutdown_undrained": 0,
    "shutdown_rejected": 0,
    "serialization_failed": 0,
    "rotation_failed": 0,
    "segments_pruned": 0,
    "oversized_dropped": 0,
}
_PENDING_HEALTH_COUNTS = dict.fromkeys(_HEALTH_COUNTS, 0)
_FALSEY = {"", "0", "false", "off", "none", "disabled", "no"}


def _resolve_queue_maxsize() -> int:
    try:
        return max(1, int(os.getenv("KAIT_ENGINE_OBSERVABILITY_TRACE_QUEUE_SIZE", "8192") or "8192"))
    except (TypeError, ValueError):
        return 8192


_WRITE_QUEUE: queue.Queue[tuple[tuple[str, ...], str] | object] = queue.Queue(maxsize=_resolve_queue_maxsize())
_WRITER_SENTINEL = object()
_WRITER_THREAD: threading.Thread | None = None
_WRITE_BATCH_MAX = 64


def _record_health(name: str, count: int = 1) -> None:
    with _HEALTH_LOCK:
        _HEALTH_COUNTS[name] += count
        _PENDING_HEALTH_COUNTS[name] += count


def get_execution_trace_writer_health() -> dict[str, int | bool]:
    """Return bounded process-local producer health without implying log durability."""
    with _HEALTH_LOCK:
        counts = dict(_HEALTH_COUNTS)
    return {
        **counts,
        "writer_contract_version": 4,
        "queue_depth": _WRITE_QUEUE.qsize(),
        "writer_alive": bool(_WRITER_THREAD and _WRITER_THREAD.is_alive()),
        "closing": _CLOSING,
        "capped": bool(_CAPPED_FILES),
    }


def _take_pending_health() -> dict[str, int]:
    with _HEALTH_LOCK:
        pending = {name: count for name, count in _PENDING_HEALTH_COUNTS.items() if count}
        for name in pending:
            _PENDING_HEALTH_COUNTS[name] = 0
    return pending


def _restore_pending_health(pending: Mapping[str, int]) -> None:
    with _HEALTH_LOCK:
        for name, count in pending.items():
            _PENDING_HEALTH_COUNTS[name] += count


def _health_line(pending: Mapping[str, int]) -> str:
    return json.dumps(
        {
            "timestamp": _utc_now_iso(),
            "phase": "execution_trace.writer_health",
            "status": "warning",
            "run_id": os.getenv("KAIT_RUN_ID") or None,
            "process_name": os.getenv("KAIT_PROCESS_NAME") or None,
            "pid": os.getpid(),
            **pending,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _rotation_marker(*, previous_path: str | None, segment_index: int, retained_segments_pruned: int = 0) -> str:
    return json.dumps(
        {
            "timestamp": _utc_now_iso(),
            "phase": "execution_trace.segment_opened",
            "status": "info",
            "run_id": os.getenv("KAIT_RUN_ID") or None,
            "process_name": os.getenv("KAIT_PROCESS_NAME") or None,
            "pid": os.getpid(),
            "segment_index": segment_index,
            "previous_segment": os.path.basename(previous_path) if previous_path else None,
            "retained_segments_pruned": retained_segments_pruned,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _cap_marker(max_file_bytes: int) -> str:
    return json.dumps(
        {
            "timestamp": _utc_now_iso(),
            "phase": "execution_trace.file_capped",
            "status": "warning",
            "run_id": os.getenv("KAIT_RUN_ID") or None,
            "process_name": os.getenv("KAIT_PROCESS_NAME") or None,
            "pid": os.getpid(),
            "max_file_bytes": max_file_bytes,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _resolve_max_segments() -> int:
    try:
        return max(1, int(os.getenv(_TRACE_MAX_SEGMENTS_ENV, str(_TRACE_MAX_SEGMENTS_DEFAULT)) or _TRACE_MAX_SEGMENTS_DEFAULT))
    except (TypeError, ValueError):
        return _TRACE_MAX_SEGMENTS_DEFAULT


def _resolve_process_lock_timeout_seconds() -> float:
    """Bounded wait for the cross-process trace-append lock.

    Three processes (backend, graph_worker_1, graph_worker_2) append to the same
    segmented trace. Measured lock waits on the live lock file: p50 0.5ms,
    p99 73ms, max 122ms; a 3-process synthetic run held the lock p50 8.5ms, max
    35ms. The previous 250ms budget sat only ~2x above the observed maximum and
    timed out 122 times in 48 minutes, and each timeout DROPS the whole batch
    (recorded as ``lock_timed_out``). The wait is bounded and only delays the
    writer thread, so a wider budget trades latency for retained records.
    """
    raw = os.getenv(_TRACE_LOCK_TIMEOUT_ENV)
    if raw is None or not str(raw).strip():
        return _TRACE_LOCK_TIMEOUT_DEFAULT_SEC
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _TRACE_LOCK_TIMEOUT_DEFAULT_SEC
    if value <= 0:
        return _TRACE_LOCK_TIMEOUT_DEFAULT_SEC
    return min(value, 30.0)


def _segment_path(base_path: str, index: int) -> str:
    path = os.path.abspath(base_path)
    if path.lower().endswith(".jsonl"):
        return f"{path[:-6]}.segment-{index:04d}.jsonl"
    return f"{path}.segment-{index:04d}.jsonl"


def _segment_index(path: str) -> int | None:
    match = _TRACE_SEGMENT_SUFFIX.search(os.path.normcase(path))
    return int(match.group(1)) if match else None


def _discover_segments(base_path: str) -> list[str]:
    path = os.path.abspath(base_path)
    parent = os.path.dirname(path) or "."
    stem = os.path.basename(path[:-6] if path.lower().endswith(".jsonl") else path)
    normalized_stem = os.path.normcase(stem)
    stem_length = len(normalized_stem)
    suffix_match = _TRACE_SEGMENT_SUFFIX.fullmatch
    try:
        names = os.listdir(parent)
    except FileNotFoundError:
        return []
    segments = []
    for name in names:
        normalized_name = os.path.normcase(name)
        if not normalized_name.startswith(normalized_stem):
            continue
        match = suffix_match(normalized_name[stem_length:])
        if match and int(match.group(1)) > 0:
            segments.append(os.path.join(parent, name))
    return sorted(segments, key=lambda item: _segment_index(item) or 0)


def _prune_old_segments(base_path: str, *, max_segments: int) -> int:
    segments = _discover_segments(base_path)
    pruned = 0
    for stale_path in segments[:-max_segments]:
        # All segment writers hold the run lock and close both descriptors per
        # append. Delete the sidecar first: if either unlink fails, do not create
        # another segment and exceed the bound. A later append retries pruning.
        close_jsonl_appender(stale_path)
        for path in (f"{stale_path}.lock", stale_path):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        pruned += 1
        _record_health("segments_pruned")
    return pruned


def _append_and_account(file_path: str, lines: tuple[str, ...], *, max_file_bytes: int | None) -> bool:
    max_segments = _resolve_max_segments()
    segmented = max_file_bytes is not None and max_segments > 1
    if not segmented:
        result = append_jsonl_records(
            file_path,
            lines,
            max_file_bytes=max_file_bytes,
            cap_marker=_cap_marker(max_file_bytes) if max_file_bytes is not None else None,
        )
    else:
        try:
            with jsonl_process_lock(
                f"{os.path.abspath(file_path)}.segments",
                timeout_seconds=_resolve_process_lock_timeout_seconds(),
            ) as acquired:
                if not acquired:
                    _record_health("lock_timed_out")
                    _record_health("lock_timed_out_segments")
                    return False
                segments = _discover_segments(file_path)
                if not lines:
                    return True
                remaining: tuple[str, ...] = ()
                launcher_segmented_run = os.getenv(_TRACE_SEGMENTED_RUN_ENV, "").strip().lower() not in _FALSEY
                if not segments and os.path.exists(file_path) and not launcher_segmented_run:
                    # Unmarked legacy-only runs stay unchanged. A launcher-marked
                    # fresh run may have a base header, but its Python producers
                    # must begin segmented capture instead of inheriting legacy cap.
                    result = append_jsonl_records(
                        file_path, lines, max_file_bytes=max_file_bytes,
                        cap_marker=_cap_marker(max_file_bytes),
                    )
                else:
                    target_path = segments[-1] if segments else _segment_path(file_path, 1)
                    fresh = not segments
                    remaining = ((_rotation_marker(previous_path=None, segment_index=1),) if fresh else ()) + lines
                while remaining:
                    result = append_jsonl_records(
                        target_path, remaining, max_file_bytes=max_file_bytes,
                        rotate_on_cap=True, close_after_write=True,
                    )
                    if result.status != "rotate_required":
                        break
                    remaining = remaining[result.records_written:]
                    if fresh and result.records_written == 0:
                        # Even the segment metadata does not fit; no rotation loop.
                        _record_health("rotation_failed")
                        return False
                    if fresh and result.records_written == 1:
                        # This record cannot fit beside a new segment's marker.
                        # Drop just that record, expose loss, and continue capture.
                        _record_health("oversized_dropped")
                        remaining = remaining[1:]
                        if not remaining:
                            return False
                        fresh = False
                        continue
                    next_index = (_segment_index(target_path) or 0) + 1
                    pruned = _prune_old_segments(file_path, max_segments=max_segments - 1)
                    marker = _rotation_marker(previous_path=target_path, segment_index=next_index, retained_segments_pruned=pruned)
                    target_path = _segment_path(file_path, next_index)
                    remaining = (marker,) + remaining
                    fresh = True
        except OSError:
            _record_health("rotation_failed")
            return False
    if result.status == "written":
        return True
    if result.status == "capped":
        _CAPPED_FILES.add(os.path.normcase(os.path.abspath(file_path)))
    elif result.status == "lock_timeout":
        _record_health("lock_timed_out")
        _record_health("lock_timed_out_data")
    else:
        _record_health("io_failed")
    return False

def _write_trace_lines_to_files(file_paths: tuple[str, ...], lines: tuple[str, ...]) -> None:
    """Write a bounded ordered JSONL batch through one process-safe append owner."""
    max_file_bytes = _resolve_max_file_bytes()
    for file_path in file_paths:
        file_key = os.path.normcase(os.path.abspath(file_path))
        if file_key in _CAPPED_FILES:
            continue
        pending = _take_pending_health()
        # Health has its own acknowledgement: a later data-batch failure must
        # not restore/repeat a loss marker that was already committed.
        if pending and not _append_and_account(file_path, (_health_line(pending),), max_file_bytes=max_file_bytes):
            _restore_pending_health(pending)
        if _append_and_account(file_path, lines, max_file_bytes=max_file_bytes):
            _project_cache_batch(file_path, lines, loss=any(value for name, value in pending.items()
                                                            if name != "segments_pruned"))


def cache_index_path(trace_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(trace_path)), "cache-observations.jsonl")


def _project_cache_batch(file_path: str, lines: tuple[str, ...], *, loss: bool = False) -> None:
    # A bounded derived index, not another execution log. Only launcher-owned
    # runs, never a caller-specified test/legacy trace or the raw envelope.
    if file_path != os.getenv(_TRACE_RUN_FILE_ENV) or not os.getenv("KAIT_RUN_ID"):
        return
    selected = tuple(line for line in lines if line.startswith('{"timestamp":') and (
        '"phase":"llm.cache.' in line[:160]
        or '"phase":"provider.openai.responses_websocket.prompt_continuity"' in line[:160]
    ))
    if not selected:
        # A general trace health event must never create a cache index on its
        # own. For an existing index, relay actual loss, not normal pruning.
        if not loss:
            return
        target = cache_index_path(file_path)
        try:
            if not os.path.isfile(target) and not _discover_segments(target):
                return
        except OSError:
            return
    try:
        from kait_os_main.core.common.observability.cache_events import index_record

        records = tuple(json.dumps(row, separators=(",", ":"), allow_nan=False) for line in selected
                        if (row := index_record(json.loads(line))) is not None)
        if loss:
            records = ('{"phase":"execution_trace.writer_health"}',) + records
        if records:
            _append_and_account(cache_index_path(file_path), records, max_file_bytes=8 * 1024 * 1024)
    except (OSError, ValueError, TypeError, ImportError, RecursionError):
        _record_health("io_failed")


def _write_trace_line_to_files(file_paths: tuple[str, ...], line: str) -> None:
    """Compatibility seam for focused tests and injected slow-writer probes."""
    _write_trace_lines_to_files(file_paths, (line,))


def _writer_loop() -> None:
    pending_item = None
    while True:
        item = pending_item if pending_item is not None else _WRITE_QUEUE.get()
        pending_item = None
        consumed = 1
        stop_after_batch = False
        try:
            if item is _WRITER_SENTINEL:
                return
            file_paths, first_line = item  # type: ignore[misc]
            lines = [first_line]
            while len(lines) < _WRITE_BATCH_MAX:
                try:
                    next_item = _WRITE_QUEUE.get_nowait()
                except queue.Empty:
                    break
                if next_item is _WRITER_SENTINEL:
                    consumed += 1
                    stop_after_batch = True
                    break
                next_paths, next_line = next_item  # type: ignore[misc]
                if next_paths != file_paths:
                    # Carry the already-dequeued item without reordering it or
                    # incrementing unfinished_tasks a second time.
                    pending_item = next_item
                    break
                consumed += 1
                lines.append(next_line)
            _write_trace_lines_to_files(file_paths, tuple(lines))
        except Exception:
            _record_health("io_failed")
        finally:
            for _ in range(consumed):
                _WRITE_QUEUE.task_done()
        if stop_after_batch:
            return


def _ensure_writer_thread() -> None:
    global _WRITER_THREAD
    with _THREAD_LOCK:
        if _WRITER_THREAD is not None and _WRITER_THREAD.is_alive():
            return
        _WRITER_THREAD = threading.Thread(
            target=_writer_loop,
            name="kait-execution-trace-writer",
            daemon=True,
        )
        _WRITER_THREAD.start()


def close_execution_trace_handles() -> None:
    """Flush queued trace writes and close open file handles.

    This may briefly block during test/orderly-shutdown boundaries, but ordinary
    emitters never perform file I/O on the caller/event-loop thread.
    """
    global _WRITER_THREAD, _CLOSING
    with _ADMISSION_LOCK:
        if _CLOSING and _WRITER_THREAD is not None and _WRITER_THREAD.is_alive():
            return
        _CLOSING = True
        thread = _WRITER_THREAD
    if thread is not None and thread.is_alive():
        try:
            _WRITE_QUEUE.put(_WRITER_SENTINEL, timeout=1.0)
            thread.join(timeout=5.0)
        except Exception:
            pass
        if not thread.is_alive():
            with _THREAD_LOCK:
                if _WRITER_THREAD is thread:
                    _WRITER_THREAD = None
    if thread is not None and thread.is_alive():
        _record_health("shutdown_undrained", _WRITE_QUEUE.unfinished_tasks)
    else:
        with _ADMISSION_LOCK:
            _CLOSING = False
        _CAPPED_FILES.clear()


atexit.register(close_execution_trace_handles)

def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _resolve_max_file_bytes() -> int | None:
    raw_value = os.getenv(_TRACE_MAX_FILE_BYTES_ENV)
    if raw_value is not None and raw_value.strip().lower() in _FALSEY:
        return None
    try:
        value = int(raw_value or _TRACE_MAX_FILE_BYTES_DEFAULT)
    except (TypeError, ValueError):
        value = _TRACE_MAX_FILE_BYTES_DEFAULT
    if value <= 0:
        return None
    return max(1024, value)


def _is_enabled() -> bool:
    raw_enabled = os.getenv(_TRACE_ENABLED_ENV)
    if raw_enabled is not None and raw_enabled.strip().lower() in _FALSEY:
        return False
    return bool(_resolve_trace_files())


def _normalize_trace_path(raw_path: str | None) -> str | None:
    if raw_path is None:
        return None
    normalized = raw_path.strip().strip('"')
    if normalized.lower() in _FALSEY:
        return None
    return normalized or None


def _resolve_trace_files() -> tuple[str, ...]:
    """Resolve the single physical observability stream for this process.

    A run-scoped file is the canonical target when configured. The legacy file
    environment variable remains a fallback for isolated tools/tests that do not
    have a launcher-owned run identity.
    """

    run_file = _normalize_trace_path(os.getenv(_TRACE_RUN_FILE_ENV))
    if run_file:
        return (run_file,)
    fallback_file = _normalize_trace_path(os.getenv(_TRACE_FILE_ENV))
    return (fallback_file,) if fallback_file else ()


def _safe_key(key: object) -> str:
    text = str(key).strip()
    if not text:
        return "_"
    return text[:128]


def _sanitize_text(value: object) -> str:
    try:
        from kait_os_main.utils.logger import redact_sensitive_text

        text = redact_sensitive_text(str(value))
    except Exception:
        return "[REDACTION_FAILED]"
    if len(text) > _MAX_STRING_LENGTH:
        return f"{text[:_MAX_STRING_LENGTH].rstrip()}…"
    return text


def _sanitize(value: Any, *, depth: int = 0, parent_key: object = None) -> Any:
    if is_sensitive_payload_key(parent_key):
        return "[REDACTED]"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _sanitize_text(value)
    if depth >= 4:
        return str(type(value).__name__)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_DICT_ITEMS:
                result["_truncated"] = True
                result["_remaining"] = len(value) - _MAX_DICT_ITEMS
                break
            safe_key = _safe_key(key)
            result[safe_key] = _sanitize(item, depth=depth + 1, parent_key=safe_key)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        sequence = list(value)
        result = [_sanitize(item, depth=depth + 1) for item in sequence[:_MAX_LIST_ITEMS]]
        if len(sequence) > _MAX_LIST_ITEMS:
            result.append({"_truncated": True, "_remaining": len(sequence) - _MAX_LIST_ITEMS})
        return result
    return _sanitize_text(value)


def _build_payload(*, phase: str, status: str, fields: Mapping[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "timestamp": _utc_now_iso(),
        "phase": str(phase or "unknown"),
        "status": str(status or "info"),
        "run_id": os.getenv("KAIT_RUN_ID") or None,
        "process_name": os.getenv("KAIT_PROCESS_NAME") or None,
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
    }
    root = os.getenv("KAIT_ROOT")
    if root:
        payload["root"] = root

    trace_context = get_event_trace_context()
    if trace_context:
        payload.update(trace_context)

    if isinstance(fields, Mapping):
        for index, (key, value) in enumerate(fields.items()):
            if index >= _MAX_DICT_ITEMS:
                payload["_truncated_fields"] = len(fields) - _MAX_DICT_ITEMS
                break
            safe_key = _safe_key(key)
            if safe_key in {"timestamp", "phase", "status", "run_id", "process_name", "pid", "thread"}:
                safe_key = f"field_{safe_key}"
            payload[safe_key] = _sanitize(value, parent_key=safe_key)
    return payload


@dataclass(slots=True)
class ExecutionTraceSpan:
    """Mutable result-field handle for one bounded execution-trace span."""

    phase: str
    span_id: str
    _started_at: float
    _finish_fields: dict[str, Any] = field(default_factory=dict)

    def add_fields(self, **fields: Any) -> None:
        """Attach bounded result metadata to the terminal span event."""

        self._finish_fields.update(fields)


@contextmanager
def execution_trace_span(
    phase: str,
    **fields: Any,
) -> Iterator[ExecutionTraceSpan]:
    """Emit one start/finish lifecycle through the existing trace owner.

    The helper intentionally records only caller-supplied structured metadata,
    duration, status, and exception type. Runtime payload/content remains outside
    this observability projection.
    """

    normalized_phase = str(phase or "unknown").strip() or "unknown"
    span_id = uuid4().hex
    started_at = time.perf_counter()
    span = ExecutionTraceSpan(
        phase=normalized_phase,
        span_id=span_id,
        _started_at=started_at,
    )
    common_fields = {
        "trace_event": "latency_span",
        "span_id": span_id,
        "span_phase": normalized_phase,
        **fields,
    }
    emit_execution_trace(
        f"{normalized_phase}.started",
        status="info",
        **common_fields,
    )
    try:
        yield span
    except BaseException as exc:
        terminal_status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
        emit_execution_trace(
            f"{normalized_phase}.finished",
            status=terminal_status,
            duration_ms=round((time.perf_counter() - started_at) * 1000.0, 3),
            error_type=type(exc).__name__,
            **common_fields,
            **span._finish_fields,
        )
        raise
    else:
        emit_execution_trace(
            f"{normalized_phase}.finished",
            status="ok",
            duration_ms=round((time.perf_counter() - started_at) * 1000.0, 3),
            **common_fields,
            **span._finish_fields,
        )


def emit_execution_trace(
    phase: str,
    *,
    status: str = "info",
    **fields: Any,
) -> None:
    """Append one structured execution-observability fact.

    The function is deliberately fire-and-forget.  A broken log path must not
    change execution behavior or mask the original runtime failure.
    """

    raw_enabled = os.getenv(_TRACE_ENABLED_ENV)
    if raw_enabled is not None and raw_enabled.strip().lower() in _FALSEY:
        return
    file_paths = _resolve_trace_files()
    if not file_paths:
        return

    try:
        payload = _build_payload(phase=phase, status=status, fields=fields)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except Exception:
        _record_health("serialization_failed")
        return

    try:
        with _ADMISSION_LOCK:
            if _CLOSING:
                _record_health("shutdown_rejected")
                return
            _ensure_writer_thread()
            _WRITE_QUEUE.put_nowait((file_paths, line))
    except queue.Full:
        _record_health("queue_dropped")
    except RuntimeError:
        _record_health("queue_dropped")


__all__ = [
    "ExecutionTraceSpan",
    "close_execution_trace_handles",
    "emit_execution_trace",
    "get_execution_trace_writer_health",
    "execution_trace_span",
]
