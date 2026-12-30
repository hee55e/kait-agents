#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gc
import json
import statistics
import time
import tracemalloc
from typing import Any
from uuid import uuid4

from kait_os_main.services.execution.journal_recovery import recover_execution_snapshot_from_events


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * q
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _build_journal_event(*, execution_id: str, seq: int, event_type: str, data: dict[str, Any], turn_id: str) -> dict[str, Any]:
    return {
        "execution_id": execution_id,
        "payload": {
            "execution_id": execution_id,
            "session_id": "session-profile",
            "turn_id": turn_id,
            "seq": seq,
            "event_type": event_type,
            "data": data,
        },
    }


def _build_events(event_count: int) -> list[dict[str, Any]]:
    execution_id = str(uuid4())
    turn_id = f"turn-{event_count}"
    events = [
        _build_journal_event(
            execution_id=execution_id,
            seq=seq,
            event_type="assistant_stream_progress",
            data={
                "content": [{"type": "text", "text": f"partial-{seq}"}],
                "metadata": {
                    "execution_id": execution_id,
                    "turn_id": turn_id,
                },
            },
            turn_id=turn_id,
        )
        for seq in range(1, event_count + 1)
    ]
    events.append(
        _build_journal_event(
            execution_id=execution_id,
            seq=event_count + 1,
            event_type="execution_completed",
            data={
                "status": "completed",
                "final_output": [{"type": "text", "text": f"final-{event_count}"}],
            },
            turn_id=turn_id,
        )
    )
    return events


def _summarize_ms(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "min_ms": round(ordered[0], 3),
        "avg_ms": round(statistics.fmean(ordered), 3),
        "p50_ms": round(_percentile(ordered, 0.50), 3),
        "p95_ms": round(_percentile(ordered, 0.95), 3),
        "max_ms": round(ordered[-1], 3),
    }


def measure_scale(*, event_count: int, warmups: int, iterations: int) -> dict[str, Any]:
    events = _build_events(event_count)

    for _ in range(max(warmups, 0)):
        snapshot = recover_execution_snapshot_from_events(events)
        assert snapshot is not None
        assert snapshot.last_seq == event_count + 1

    gc.collect()
    tracemalloc.start()
    start_current, _ = tracemalloc.get_traced_memory()
    timings_ms: list[float] = []
    last_snapshot = None
    for _ in range(iterations):
        gc.collect()
        started = time.perf_counter()
        last_snapshot = recover_execution_snapshot_from_events(events)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        timings_ms.append(elapsed_ms)
    gc.collect()
    end_current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert last_snapshot is not None
    events_processed = len(events)
    avg_ms = statistics.fmean(timings_ms)
    return {
        "event_count": events_processed,
        "iterations": iterations,
        "warmups": warmups,
        "timing": _summarize_ms(timings_ms),
        "throughput": {
            "events_per_sec_avg": round(events_processed / (avg_ms / 1000.0), 3),
        },
        "memory": {
            "retained_kib": round((end_current - start_current) / 1024.0, 3),
            "peak_kib": round(peak / 1024.0, 3),
        },
        "last_result": {
            "last_seq": last_snapshot.last_seq,
            "status": last_snapshot.status,
            "terminalized": last_snapshot.terminalized,
        },
    }


def measure_soak(*, event_count: int, loops: int, checkpoint_interval: int) -> dict[str, Any]:
    events = _build_events(event_count)
    gc.collect()
    baseline_tracked_objects = len(gc.get_objects())
    checkpoints: list[dict[str, Any]] = []
    timings_ms: list[float] = []

    tracemalloc.start()
    start_current, _ = tracemalloc.get_traced_memory()
    for loop_index in range(1, loops + 1):
        started = time.perf_counter()
        snapshot = recover_execution_snapshot_from_events(events)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        timings_ms.append(elapsed_ms)
        assert snapshot is not None
        if loop_index % checkpoint_interval == 0 or loop_index == loops:
            gc.collect()
            current, peak = tracemalloc.get_traced_memory()
            checkpoints.append(
                {
                    "loop": loop_index,
                    "current_kib": round(current / 1024.0, 3),
                    "peak_kib": round(peak / 1024.0, 3),
                    "gc_tracked_objects_delta": len(gc.get_objects()) - baseline_tracked_objects,
                }
            )
    gc.collect()
    end_current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "event_count": len(events),
        "loops": loops,
        "checkpoint_interval": checkpoint_interval,
        "timing": _summarize_ms(timings_ms),
        "memory": {
            "retained_kib": round((end_current - start_current) / 1024.0, 3),
            "peak_kib": round(peak / 1024.0, 3),
            "gc_tracked_objects_delta_final": len(gc.get_objects()) - baseline_tracked_objects,
        },
        "checkpoints": checkpoints,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile journal recovery scaling and retention.")
    parser.add_argument("--scales", type=int, nargs="+", default=[10000, 50000])
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--soak-event-count", type=int, default=10000)
    parser.add_argument("--soak-loops", type=int, default=30)
    parser.add_argument("--soak-checkpoint-interval", type=int, default=5)
    args = parser.parse_args()

    report = {
        "meta": {
            "time_unit": "ms",
            "memory_unit": "KiB",
            "scales": args.scales,
            "warmups": args.warmups,
            "iterations": args.iterations,
            "soak_event_count": args.soak_event_count,
            "soak_loops": args.soak_loops,
            "soak_checkpoint_interval": args.soak_checkpoint_interval,
        },
        "scale_curve": [
            measure_scale(event_count=event_count, warmups=args.warmups, iterations=args.iterations)
            for event_count in args.scales
        ],
        "soak": measure_soak(
            event_count=args.soak_event_count,
            loops=args.soak_loops,
            checkpoint_interval=args.soak_checkpoint_interval,
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
