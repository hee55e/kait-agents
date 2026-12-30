"""Summarize KAIT Studio latency probes from the live observability JSONL logs.

Read-only and bounded: it byte-prefilters each line before parsing JSON, so a
multi-hundred-megabyte segment set is scanned in seconds instead of minutes.
It never writes into the log directory and never mutates runtime state.

Examples:
    python -m kait_os_main.scripts.summarize_studio_latency --run-id 1797959626
    python -m kait_os_main.scripts.summarize_studio_latency --latest --since 2026-12-23T06:00:00Z
    python -m kait_os_main.scripts.summarize_studio_latency --latest --json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence


_DEFAULT_LOG_DIR = os.path.join(".kait-runtime", "logs")
# Probe operations whose wall time is caller/observer occupancy, not runtime cost.
_NON_TARGET_OPERATIONS = frozenset(
    {
        "generate",
        "run_and_wait",
        "status",
        "logs",
        "ai_network",
        "discovery",
    }
)
_BYTE_MARKERS = (b'"latency_probe"', b'"db.pool.checkin"', b'"db.session.open"')


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * q
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _last_record_timestamp(path: str) -> datetime | None:
    """Timestamp of the final record in one segment file, or None when unknown.

    Reads only the file tail so a multi-hundred-megabyte segment is never scanned.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, size - 65536))
            tail = handle.read()
    except OSError:
        return None
    for raw in reversed(tail.splitlines()):
        if b'"timestamp"' not in raw:
            continue
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        parsed = _parse_ts(record.get("timestamp"))
        if parsed is not None:
            return parsed
    try:
        return datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)
    except OSError:
        return None


def _run_reaches_since(paths: Sequence[str], since: datetime) -> bool:
    for path in paths:
        last = _last_record_timestamp(path)
        if last is not None and last >= since:
            return True
    return False


def _resolve_segments(
    log_dir: str,
    *,
    run_id: str | None,
    latest: bool,
    since: datetime | None = None,
) -> list[str]:
    pattern = "engine-observability-*.jsonl"
    paths = sorted(glob.glob(os.path.join(log_dir, pattern)))
    if not paths:
        return []
    if run_id:
        return [p for p in paths if f"engine-observability-{run_id}." in os.path.basename(p)]
    if latest:
        runs: dict[str, list[str]] = defaultdict(list)
        for p in paths:
            base = os.path.basename(p)
            parts = base.split(".")
            if len(parts) >= 2:
                runs[parts[0].split("-")[-1]].append(p)
        if not runs:
            return []
        newest = max(runs, key=lambda r: max(os.path.getmtime(x) for x in runs[r]))
        if since is None:
            return sorted(runs[newest])
        # A generation swap mid-window leaves the previous run holding most of
        # the window's records. Keep every run that wrote at or after `since`
        # instead of dropping it behind the newest run id.
        qualifying = [r for r in runs if _run_reaches_since(runs[r], since)]
        if not qualifying:
            return sorted(runs[newest])
        return sorted(p for r in qualifying for p in runs[r])
    return paths


def _iter_matching_lines(paths: Iterable[str], since: datetime | None) -> Iterable[dict[str, Any]]:
    for path in paths:
        try:
            handle = open(path, "rb")
        except OSError:
            continue
        with handle:
            for raw in handle:
                if not any(marker in raw for marker in _BYTE_MARKERS):
                    continue
                try:
                    record = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    continue
                if since is not None:
                    ts = _parse_ts(record.get("timestamp"))
                    if ts is None or ts < since:
                        continue
                yield record


def summarize(
    paths: Sequence[str],
    *,
    since: datetime | None = None,
    min_duration_ms: float = 0.0,
) -> dict[str, Any]:
    probes: dict[str, list[float]] = defaultdict(list)
    checkin_ms: dict[str, list[float]] = defaultdict(list)
    # Budgets are declared per (operation, bottleneck_phase): the same operation
    # can carry a 250ms tool-gate budget on its dispatch phase and none on its
    # context_filter phase. Aggregating per operation would mix the two.
    budget_target: dict[tuple[str, str], float] = {}
    budget_n: dict[tuple[str, str], int] = defaultdict(int)
    budget_over: dict[tuple[str, str], int] = defaultdict(int)
    session_open = 0
    probe_count = 0
    slowest: list[dict[str, Any]] = []
    stream_accumulators: list[dict[str, Any]] = []

    for record in _iter_matching_lines(paths, since):
        phase = str(record.get("phase") or "")
        if phase == "latency_probe":
            operation = str(record.get("operation") or "unknown")
            duration = record.get("duration_ms")
            if not isinstance(duration, (int, float)):
                continue
            probe_count += 1
            # A probe carrying stream_duration_ms is a whole-stream accumulator:
            # duration_ms is local_overhead_ms_total summed across every chunk of
            # the stream (hours), not one operation's latency. Ranking it beside
            # per-operation probes reports a 3-hour stream as a 66-second stall.
            if isinstance(record.get("stream_duration_ms"), (int, float)):
                chunks = record.get("chunk_count")
                chunk_count = int(chunks) if isinstance(chunks, (int, float)) else 0
                stream_accumulators.append(
                    {
                        "timestamp": record.get("timestamp"),
                        "operation": operation,
                        "cumulative_ms": round(float(duration), 1),
                        "stream_duration_ms": round(float(record["stream_duration_ms"]), 1),
                        "chunk_count": chunk_count,
                        "us_per_chunk": (
                            round(float(duration) * 1000.0 / chunk_count, 2) if chunk_count else None
                        ),
                        "process_event_max_ms": record.get("process_event_max_ms"),
                        "process_event_slowest_event_type": record.get(
                            "process_event_slowest_event_type"
                        ),
                        "cognitive_snapshot_count": record.get("cognitive_snapshot_count"),
                        "cognitive_snapshot_payload_bytes": record.get(
                            "cognitive_snapshot_payload_bytes"
                        ),
                        "pid": record.get("pid"),
                        "run_id": record.get("run_id"),
                    }
                )
                continue
            probes[operation].append(float(duration))
            bottleneck_phase = record.get("bottleneck_phase")
            declared = record.get("performance_budget_target_ms")
            if isinstance(declared, (int, float)) and declared > 0:
                budget_key = (operation, str(bottleneck_phase or ""))
                budget_target[budget_key] = float(declared)
                budget_n[budget_key] += 1
                if float(duration) > float(declared):
                    budget_over[budget_key] += 1
            if duration >= min_duration_ms:
                slowest.append(
                    {
                        "timestamp": record.get("timestamp"),
                        "operation": operation,
                        "duration_ms": round(float(duration), 1),
                        "execution_id": record.get("execution_id"),
                        "process_name": record.get("process_name"),
                        "bottleneck_phase": bottleneck_phase,
                        "pid": record.get("pid"),
                        "run_id": record.get("run_id"),
                        "tool_name": record.get("tool_name"),
                        "tool_action": record.get("tool_action"),
                        "budget_ms": declared if isinstance(declared, (int, float)) else None,
                    }
                )
        elif phase == "db.pool.checkin":
            duration = record.get("duration_ms")
            if isinstance(duration, (int, float)):
                purpose = str(record.get("purpose") or "unspecified")
                checkin_ms[purpose].append(float(duration))
        elif phase == "db.session.open":
            session_open += 1

    def _stats(values: list[float]) -> dict[str, float]:
        return {
            "n": len(values),
            "p50": round(_percentile(values, 0.50), 1),
            "p90": round(_percentile(values, 0.90), 1),
            "p99": round(_percentile(values, 0.99), 1),
            "max": round(max(values), 1),
            "sum_s": round(sum(values) / 1000.0, 1),
        }

    operations = {
        op: {**_stats(values), "target": op not in _NON_TARGET_OPERATIONS}
        for op, values in probes.items()
    }
    slowest.sort(key=lambda item: -float(item["duration_ms"]))
    return {
        "segments": [os.path.basename(p) for p in paths],
        "since": since.isoformat() if since else None,
        "latency_probe_count": probe_count,
        "operations": dict(
            sorted(operations.items(), key=lambda kv: -kv[1]["p90"])
        ),
        "slowest": slowest[:20],
        "stream_accumulators": sorted(
            stream_accumulators, key=lambda item: -float(item["cumulative_ms"])
        ),
        "budget_exceedance": [
            {
                "operation": operation,
                "bottleneck_phase": phase,
                "budget_ms": round(budget_target[(operation, phase)], 1),
                "n": budget_n[(operation, phase)],
                "over_budget": budget_over[(operation, phase)],
            }
            for operation, phase in sorted(
                budget_target,
                key=lambda k: (-budget_over[k], -budget_n[k]),
            )
        ],
        "db_pool_checkin": {
            purpose: _stats(values) for purpose, values in sorted(checkin_ms.items())
        },
        "db_session_open": session_open,
    }


def _format_table(summary: dict[str, Any]) -> str:
    lines = [
        f"segments={len(summary['segments'])} probes={summary['latency_probe_count']} since={summary['since']}",
        "",
        "| operation | n | p50 | p90 | p99 | max | sum_s | target |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for op, stats in summary["operations"].items():
        lines.append(
            "| {op} | {n} | {p50} | {p90} | {p99} | {mx} | {s} | {t} |".format(
                op=op,
                n=stats["n"],
                p50=stats["p50"],
                p90=stats["p90"],
                p99=stats["p99"],
                mx=stats["max"],
                s=stats["sum_s"],
                t="yes" if stats["target"] else "no",
            )
        )
    lines.append("")
    lines.append("db.pool.checkin by purpose:")
    for purpose, stats in summary["db_pool_checkin"].items():
        lines.append(
            f"  {purpose}: n={stats['n']} p50={stats['p50']} p90={stats['p90']} "
            f"p99={stats['p99']} max={stats['max']} sum_s={stats['sum_s']}"
        )
    lines.append(f"db.session.open: {summary['db_session_open']}")
    if summary.get("stream_accumulators"):
        lines.append("")
        lines.append(
            "stream accumulators (cumulative_ms = whole-stream local overhead total, not one operation):"
        )
        for item in summary["stream_accumulators"][:10]:
            hours = float(item.get("stream_duration_ms") or 0.0) / 3_600_000.0
            lines.append(
                f"  {item['timestamp']} {item['operation']} cumulative={item['cumulative_ms']}ms "
                f"stream={hours:.2f}h chunks={item['chunk_count']} "
                f"us/chunk={item.get('us_per_chunk')} "
                f"process_max={item.get('process_event_max_ms')}ms "
                f"({item.get('process_event_slowest_event_type')}) "
                f"snapshot_bytes={item.get('cognitive_snapshot_payload_bytes')}"
            )
    if summary["slowest"]:
        lines.append("")
        lines.append("slowest probes:")
        for item in summary["slowest"][:10]:
            detail = " ".join(
                str(value)
                for value in (
                    item.get("process_name"),
                    item.get("bottleneck_phase"),
                    item.get("tool_name"),
                    item.get("tool_action"),
                    item.get("pid"),
                )
                if value not in (None, "")
            )
            lines.append(
                f"  {item['timestamp']} {item['operation']} {item['duration_ms']}ms {detail}"
            )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", default=_DEFAULT_LOG_DIR, help="Observability log directory.")
    parser.add_argument("--run-id", default=None, help="Exact run id, e.g. 1797959626.")
    parser.add_argument(
        "--latest",
        action="store_true",
        help=(
            "Use the newest run id present in the log dir. With --since, include every run "
            "that wrote at or after --since so a generation swap mid-window is not dropped."
        ),
    )
    parser.add_argument("--since", default=None, help="Only count records at or after this ISO timestamp.")
    parser.add_argument("--min-duration-ms", type=float, default=0.0, help="Slowest-list threshold.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    since = _parse_ts(args.since) if args.since else None
    paths = _resolve_segments(
        args.log_dir,
        run_id=args.run_id,
        latest=bool(args.latest) or not args.run_id,
        since=since,
    )
    if not paths:
        print("no observability segments matched")
        return 1
    summary = summarize(paths, since=since, min_duration_ms=args.min_duration_ms)
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json else _format_table(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
