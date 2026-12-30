#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import statistics
from pathlib import Path

_LOG_PATTERN = re.compile(
    r"assistant_upsert(?:_failed)?\s+"
    r"op=(?P<op>\S+)\s+"
    r"session_id=(?P<session_id>\S+)\s+"
    r"message_id=(?P<message_id>\S+)\s+"
    r"stage=(?P<stage>\S+)\s+"
    r"stream_progress=(?P<stream_progress>\S+)\s+"
    r"metadata_bytes=(?P<metadata_bytes>-?\d+)\s+"
    r"payload_bytes=(?P<payload_bytes>-?\d+)\s+"
    r"content_bytes=(?P<content_bytes>-?\d+)\s+"
    r"pipeline_bytes=(?P<pipeline_bytes>-?\d+)\s+"
    r"tool_calls_bytes=(?P<tool_calls_bytes>-?\d+)\s+"
    r"elapsed_ms=(?P<elapsed_ms>[0-9]*\.?[0-9]+)"
)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    rank = (len(values) - 1) * q
    lower = int(rank)
    upper = min(lower + 1, len(values) - 1)
    if lower == upper:
        return values[lower]
    weight = rank - lower
    return values[lower] * (1.0 - weight) + values[upper] * weight


def _parse_metrics(lines: list[str]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        match = _LOG_PATTERN.search(line)
        if not match:
            continue
        rows.append(
            {
                "op": match.group("op"),
                "stage": match.group("stage"),
                "stream_progress": match.group("stream_progress").lower() == "true",
                "elapsed_ms": float(match.group("elapsed_ms")),
                "metadata_bytes": int(match.group("metadata_bytes")),
                "payload_bytes": int(match.group("payload_bytes")),
            }
        )
    return rows


def _fmt(value: float) -> str:
    return f"{value:.2f}"


def _summarize(rows: list[dict[str, object]]) -> str:
    if not rows:
        return "No assistant_upsert perf lines found."

    elapsed_values = sorted(float(row["elapsed_ms"]) for row in rows)
    metadata_values = sorted(max(int(row["metadata_bytes"]), 0) for row in rows)
    payload_values = sorted(max(int(row["payload_bytes"]), 0) for row in rows)

    lines: list[str] = []
    lines.append(f"total_rows={len(rows)}")
    lines.append(
        "global "
        f"elapsed_avg_ms={_fmt(statistics.fmean(elapsed_values))} "
        f"elapsed_p50_ms={_fmt(_percentile(elapsed_values, 0.50))} "
        f"elapsed_p95_ms={_fmt(_percentile(elapsed_values, 0.95))} "
        f"metadata_avg_bytes={_fmt(statistics.fmean(metadata_values))} "
        f"payload_avg_bytes={_fmt(statistics.fmean(payload_values))}"
    )

    groups: dict[tuple[str, str, bool], list[dict[str, object]]] = {}
    for row in rows:
        key = (
            str(row["op"]),
            str(row["stage"]),
            bool(row["stream_progress"]),
        )
        groups.setdefault(key, []).append(row)

    lines.append("by_group")
    for key in sorted(groups.keys()):
        grouped = groups[key]
        elapsed = sorted(float(item["elapsed_ms"]) for item in grouped)
        metadata = sorted(max(int(item["metadata_bytes"]), 0) for item in grouped)
        payload = sorted(max(int(item["payload_bytes"]), 0) for item in grouped)
        lines.append(
            f"op={key[0]} stage={key[1]} stream_progress={str(key[2]).lower()} "
            f"count={len(grouped)} "
            f"elapsed_avg_ms={_fmt(statistics.fmean(elapsed))} "
            f"elapsed_p50_ms={_fmt(_percentile(elapsed, 0.50))} "
            f"elapsed_p95_ms={_fmt(_percentile(elapsed, 0.95))} "
            f"metadata_avg_bytes={_fmt(statistics.fmean(metadata))} "
            f"payload_avg_bytes={_fmt(statistics.fmean(payload))}"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze MessageRepository assistant_upsert perf logs.")
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        help="Log file path. Repeatable. If omitted, reads from stdin.",
    )
    args = parser.parse_args()

    lines: list[str] = []
    if args.file:
        for file_path in args.file:
            path = Path(file_path)
            if not path.exists():
                raise FileNotFoundError(f"log file not found: {file_path}")
            lines.extend(path.read_text(encoding="utf-8", errors="ignore").splitlines())
    else:
        import sys

        lines = sys.stdin.read().splitlines()

    rows = _parse_metrics(lines)
    print(_summarize(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
