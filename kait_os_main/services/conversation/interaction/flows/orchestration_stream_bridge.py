from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.utils.json_utils import safe_json_dumps

_DEFAULT_STREAM_BRIDGE_QUEUE_MAXSIZE = 256
_MAX_STREAM_BRIDGE_QUEUE_MAXSIZE = 4096
_DEFAULT_STREAM_BRIDGE_PREFETCH_MAX_EVENTS = 16
_MAX_STREAM_BRIDGE_PREFETCH_MAX_EVENTS = 512
_GAP_SAMPLE_LIMIT = 4096
_EVENT_BYTE_SAMPLE_LIMIT = 4096
_STREAM_BRIDGE_QUEUE_MAXSIZE_ENV = "KAIT_CONVERSATION_STREAM_BRIDGE_QUEUE_MAXSIZE"
_STREAM_BRIDGE_PREFETCH_MAX_EVENTS_ENV = "KAIT_CONVERSATION_STREAM_BRIDGE_PREFETCH_MAX_EVENTS"


def resolve_stream_bridge_queue_maxsize(raw_value: Any | None = None) -> int:
    value = os.getenv(_STREAM_BRIDGE_QUEUE_MAXSIZE_ENV) if raw_value is None else raw_value
    if value is None or value == "":
        return _DEFAULT_STREAM_BRIDGE_QUEUE_MAXSIZE
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_STREAM_BRIDGE_QUEUE_MAXSIZE
    return min(_MAX_STREAM_BRIDGE_QUEUE_MAXSIZE, max(1, parsed))


def resolve_stream_bridge_prefetch_max_events(
    *,
    queue_maxsize: int,
    raw_value: Any | None = None,
) -> int:
    try:
        queue_bound = max(1, int(queue_maxsize))
    except (TypeError, ValueError):
        queue_bound = _DEFAULT_STREAM_BRIDGE_QUEUE_MAXSIZE
    default_value = min(queue_bound, _DEFAULT_STREAM_BRIDGE_PREFETCH_MAX_EVENTS)
    value = os.getenv(_STREAM_BRIDGE_PREFETCH_MAX_EVENTS_ENV) if raw_value is None else raw_value
    if value is None or value == "":
        return default_value
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default_value
    max_allowed = min(queue_bound, _MAX_STREAM_BRIDGE_PREFETCH_MAX_EVENTS)
    return min(max_allowed, max(1, parsed))


def _percentile_ms(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    sorted_samples = sorted(samples)
    index = min(len(sorted_samples) - 1, max(0, int(round((len(sorted_samples) - 1) * percentile))))
    return round(sorted_samples[index], 3)


def _estimate_event_bytes(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return len(value)
    try:
        return len(safe_json_dumps(value, ensure_ascii=False).encode("utf-8"))
    except Exception:
        return len(repr(value).encode("utf-8", errors="replace"))


@dataclass(slots=True)
class _BridgeRecord:
    kind: str
    value: Any = None
    exception: Exception | None = None
    upstream_read_at: float | None = None


class BoundedStreamDeliveryBridge:
    """Bounded delivery adapter between upstream stream reads and client sends.

    The bridge owns no completion or durability semantics. It only decouples the
    upstream iterator from downstream transport waits until the bounded queue is
    full, at which point backpressure is explicit and traced.
    """

    def __init__(
        self,
        source,
        *,
        operation: str,
        queue_maxsize: int | None = None,
        trace_context: dict[str, Any] | None = None,
        prefetch_max_events: int | None = None,
        slow_send_threshold_ms: float = 1000.0,
    ) -> None:
        self._source = source.__aiter__() if hasattr(source, "__aiter__") else source
        self._operation = operation
        self._queue_maxsize = resolve_stream_bridge_queue_maxsize(queue_maxsize)
        self._queue: asyncio.Queue[_BridgeRecord] = asyncio.Queue(maxsize=self._queue_maxsize)
        self._prefetch_max_events = resolve_stream_bridge_prefetch_max_events(
            queue_maxsize=self._queue_maxsize,
            raw_value=prefetch_max_events,
        )
        self._trace_context = dict(trace_context or {})
        self._slow_send_threshold_ms = max(0.0, slow_send_threshold_ms)
        self._drain_task: asyncio.Task[None] | None = None
        self._started_at = time.perf_counter()
        self._upstream_status = "pending"
        self._summary_emitted = False
        self._closed = False

        self.upstream_event_count = 0
        self.downstream_event_count = 0
        self.queue_full_count = 0
        self.queue_wait_ms_total = 0.0
        self.queue_wait_ms_max = 0.0
        self.prefetch_wait_count = 0
        self.prefetch_wait_ms_total = 0.0
        self.prefetch_wait_ms_max = 0.0
        self.transport_send_wait_ms_total = 0.0
        self.transport_send_wait_ms_max = 0.0
        self.transport_send_slow_count = 0
        self.drain_task_cancelled = False
        self._downstream_advanced = asyncio.Event()
        self._gap_samples: list[float] = []
        self._gap_ms_max = 0.0
        self.event_bytes_total = 0
        self.event_bytes_max = 0
        self._event_byte_samples: list[int] = []

    @property
    def queue_maxsize(self) -> int:
        return self._queue_maxsize

    def __aiter__(self):
        self._ensure_started()
        return self

    async def __anext__(self):
        self._ensure_started()
        record = await self._queue.get()
        if record.kind == "event":
            self.downstream_event_count += 1
            self._downstream_advanced.set()
            if record.upstream_read_at is not None:
                gap_ms = max(0.0, (time.perf_counter() - record.upstream_read_at) * 1000)
                self._gap_ms_max = max(self._gap_ms_max, gap_ms)
                if len(self._gap_samples) < _GAP_SAMPLE_LIMIT:
                    self._gap_samples.append(gap_ms)
            return record.value
        if record.kind == "exception":
            await self.aclose(cancel_upstream=False)
            assert record.exception is not None
            raise record.exception
        await self.aclose(cancel_upstream=False)
        raise StopAsyncIteration

    def observe_transport_send_wait(self, duration_ms: float) -> None:
        resolved = max(0.0, float(duration_ms))
        self.transport_send_wait_ms_total += resolved
        self.transport_send_wait_ms_max = max(self.transport_send_wait_ms_max, resolved)
        if resolved >= self._slow_send_threshold_ms:
            self.transport_send_slow_count += 1

    async def aclose(self, *, cancel_upstream: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        task = self._drain_task
        if task is not None and not task.done() and cancel_upstream:
            self.drain_task_cancelled = True
            task.cancel()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                self.drain_task_cancelled = True
            except Exception:
                if self._upstream_status == "pending":
                    self._upstream_status = "error"
        self._emit_summary()

    def snapshot(self) -> dict[str, Any]:
        return self._summary_fields()

    def _ensure_started(self) -> None:
        if self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain(), name=f"{self._operation}_stream_bridge")

    async def _drain(self) -> None:
        self._upstream_status = "running"
        close_source = getattr(self._source, "aclose", None)
        try:
            while True:
                while self.upstream_event_count - self.downstream_event_count >= self._prefetch_max_events:
                    self.prefetch_wait_count += 1
                    self._downstream_advanced.clear()
                    wait_started_at = time.perf_counter()
                    try:
                        await self._downstream_advanced.wait()
                    finally:
                        wait_ms = max(0.0, (time.perf_counter() - wait_started_at) * 1000)
                        self.prefetch_wait_ms_total += wait_ms
                        self.prefetch_wait_ms_max = max(self.prefetch_wait_ms_max, wait_ms)
                try:
                    item = await self._source.__anext__()
                except StopAsyncIteration:
                    break
                self.upstream_event_count += 1
                event_bytes = _estimate_event_bytes(item)
                self.event_bytes_total += event_bytes
                self.event_bytes_max = max(self.event_bytes_max, event_bytes)
                if len(self._event_byte_samples) < _EVENT_BYTE_SAMPLE_LIMIT:
                    self._event_byte_samples.append(event_bytes)
                await self._put(_BridgeRecord(kind="event", value=item, upstream_read_at=time.perf_counter()))
            self._upstream_status = "completed"
            await self._put(_BridgeRecord(kind="end"))
        except asyncio.CancelledError:
            self.drain_task_cancelled = True
            self._upstream_status = "cancelled"
            raise
        except Exception as exc:
            self._upstream_status = "error"
            await self._put(_BridgeRecord(kind="exception", exception=exc))
        finally:
            if callable(close_source):
                try:
                    await close_source()
                except (asyncio.CancelledError, Exception):
                    pass

    async def _put(self, record: _BridgeRecord) -> None:
        wait_started_at: float | None = None
        if self._queue.full():
            self.queue_full_count += 1
            wait_started_at = time.perf_counter()
        try:
            await self._queue.put(record)
        finally:
            if wait_started_at is not None:
                wait_ms = max(0.0, (time.perf_counter() - wait_started_at) * 1000)
                self.queue_wait_ms_total += wait_ms
                self.queue_wait_ms_max = max(self.queue_wait_ms_max, wait_ms)

    def _summary_fields(self) -> dict[str, Any]:
        return {
            **self._trace_context,
            "performance_budget_name": "streaming_delivery_efficiency",
            "operation": self._operation,
            "stream_bridge_queue_maxsize": self._queue_maxsize,
            "stream_bridge_prefetch_max_events": self._prefetch_max_events,
            "stream_bridge_queue_full_count": self.queue_full_count,
            "stream_bridge_queue_wait_ms_total": round(self.queue_wait_ms_total, 3),
            "stream_bridge_queue_wait_ms_max": round(self.queue_wait_ms_max, 3),
            "stream_bridge_prefetch_wait_count": self.prefetch_wait_count,
            "stream_bridge_prefetch_wait_ms_total": round(self.prefetch_wait_ms_total, 3),
            "stream_bridge_prefetch_wait_ms_max": round(self.prefetch_wait_ms_max, 3),
            "stream_bridge_drain_task_cancelled": self.drain_task_cancelled,
            "stream_bridge_upstream_status": self._upstream_status,
            "stream_bridge_upstream_event_count": self.upstream_event_count,
            "stream_bridge_downstream_event_count": self.downstream_event_count,
            "stream_bridge_event_bytes_total": self.event_bytes_total,
            "stream_bridge_event_bytes_p50": _percentile_ms([float(value) for value in self._event_byte_samples], 0.50),
            "stream_bridge_event_bytes_p95": _percentile_ms([float(value) for value in self._event_byte_samples], 0.95),
            "stream_bridge_event_bytes_max": self.event_bytes_max,
            "transport_send_wait_ms_total": round(self.transport_send_wait_ms_total, 3),
            "transport_send_wait_ms_max": round(self.transport_send_wait_ms_max, 3),
            "transport_send_slow_count": self.transport_send_slow_count,
            "upstream_read_to_downstream_send_gap_ms_p95": _percentile_ms(self._gap_samples, 0.95),
            "upstream_read_to_downstream_send_gap_ms_max": round(self._gap_ms_max, 3),
            "duration_ms": int((time.perf_counter() - self._started_at) * 1000),
        }

    def _emit_summary(self) -> None:
        if self._summary_emitted:
            return
        self._summary_emitted = True
        emit_execution_trace(
            "conversation.stream_bridge.finished",
            **self._summary_fields(),
        )


__all__ = [
    "BoundedStreamDeliveryBridge",
    "resolve_stream_bridge_prefetch_max_events",
    "resolve_stream_bridge_queue_maxsize",
]
