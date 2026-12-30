"""Filesystem tool observability metrics (lightweight in-memory)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

_WINDOW_SIZE = 500
_LOCK = Lock()


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * pct))
    idx = max(0, min(len(ordered) - 1, idx))
    return int(ordered[idx])


@dataclass(slots=True)
class _ToolMetricWindow:
    latencies_ms: deque[int] = field(default_factory=lambda: deque(maxlen=_WINDOW_SIZE))
    failures: deque[int] = field(default_factory=lambda: deque(maxlen=_WINDOW_SIZE))

    def record(self, *, success: bool, duration_ms: int) -> None:
        self.latencies_ms.append(max(0, int(duration_ms)))
        self.failures.append(0 if success else 1)

    def snapshot(self) -> dict[str, Any]:
        latencies = list(self.latencies_ms)
        failures = list(self.failures)
        count = len(latencies)
        if count == 0:
            return {
                "count": 0,
                "failure_rate": 0.0,
                "avg_ms": 0,
                "p95_ms": 0,
                "p99_ms": 0,
            }
        return {
            "count": count,
            "failure_rate": float(sum(failures) / count),
            "avg_ms": int(sum(latencies) / count),
            "p95_ms": _percentile(latencies, 0.95),
            "p99_ms": _percentile(latencies, 0.99),
        }


_METRICS: dict[str, _ToolMetricWindow] = {}


def record_filesystem_tool_metric(tool_name: str, *, success: bool, duration_ms: int) -> None:
    name = str(tool_name or "unknown")
    with _LOCK:
        window = _METRICS.setdefault(name, _ToolMetricWindow())
        window.record(success=success, duration_ms=duration_ms)


def snapshot_filesystem_tool_metrics(tool_name: str | None = None) -> dict[str, Any]:
    with _LOCK:
        if tool_name is not None:
            window = _METRICS.get(str(tool_name))
            return {str(tool_name): window.snapshot() if window else _ToolMetricWindow().snapshot()}
        return {name: window.snapshot() for name, window in _METRICS.items()}


__all__ = [
    "record_filesystem_tool_metric",
    "snapshot_filesystem_tool_metrics",
]

