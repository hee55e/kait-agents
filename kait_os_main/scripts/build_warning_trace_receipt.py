"""Build a daily runtime warning trace receipt from existing JSONL traces.

Examples:
    # Use KAIT runtime defaults (.kait-runtime/logs + KAIT DOCS output)
    python -m kait_os_main.scripts.build_warning_trace_receipt --date 2026-05-02

    # Daily automation after midnight for the previous KST operational day
    python -m kait_os_main.scripts.build_warning_trace_receipt --previous-day --timezone Asia/Seoul
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Sequence

from kait_os_main.core.common.observability.warning_trace_clusters import (
    resolve_default_warning_trace_files,
    resolve_warning_trace_receipt_output_path,
    resolve_warning_trace_receipt_timezone,
    write_daily_warning_trace_receipt,
)


def _parse_date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trace-file",
        action="append",
        default=[],
        help="JSONL engine problem/observability trace file. Can be passed multiple times. Defaults to KAIT runtime logs.",
    )
    parser.add_argument(
        "--root",
        help="KAIT repository/runtime root. Defaults to KAIT_ROOT or nearest parent containing .kait-runtime/KAIT DOCS.",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        help="Receipt date timezone, e.g. UTC or Asia/Seoul. Defaults to KAIT_WARNING_TRACE_RECEIPT_TIMEZONE or UTC.",
    )
    parser.add_argument(
        "--date",
        help="Receipt date in YYYY-MM-DD. Defaults to today in the selected timezone and filters only matching trace timestamps.",
    )
    parser.add_argument(
        "--previous-day",
        action="store_true",
        help="Use yesterday in the selected timezone. Useful for after-midnight daily automation.",
    )
    parser.add_argument(
        "--all-dates",
        action="store_true",
        help="Do not filter records by date.",
    )
    parser.add_argument(
        "--lease-hold-warning-ms",
        type=float,
        default=None,
        help="Provider acquired->released lease hold duration threshold for derived lease-hold clusters. Defaults to KAIT_PROVIDER_STREAM_LEASE_HOLD_WARNING_MS or 30000.",
    )
    parser.add_argument(
        "--provider-queue-wait-warning-ms",
        type=float,
        default=None,
        help="Provider concurrency queue wait threshold for derived queue-wait clusters. Defaults to KAIT_PROVIDER_CONCURRENCY_WAIT_WARNING_MS or 1000.",
    )
    parser.add_argument(
        "--include-fixtures",
        action="store_true",
        help="Include test/fixture-like records such as test_phase, probe_tool, and synthetic provider fixture keys.",
    )
    parser.add_argument(
        "--output",
        help="Markdown receipt path. Defaults under .kait-runtime/evidence/receipts/performance/.",
    )
    return parser


def _resolve_receipt_date(*, all_dates: bool, explicit_date: str | None, previous_day: bool, timezone_name: str | None) -> date | None:
    if all_dates:
        return None
    parsed = _parse_date(explicit_date)
    if parsed is not None:
        if previous_day:
            raise ValueError("--date and --previous-day cannot be combined")
        return parsed
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = datetime.now(receipt_tz).date()
    if previous_day:
        return day - timedelta(days=1)
    return day


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        receipt_date = _resolve_receipt_date(
            all_dates=bool(args.all_dates),
            explicit_date=args.date,
            previous_day=bool(args.previous_day),
            timezone_name=args.timezone,
        )
    except ValueError as exc:
        parser.error(str(exc))

    trace_files = [Path(path) for path in (args.trace_file or [])]
    if not trace_files:
        trace_files = resolve_default_warning_trace_files(
            root=args.root,
            receipt_date=receipt_date,
            timezone_name=args.timezone,
        )
    if not trace_files:
        parser.error("No trace files provided and no KAIT runtime trace files were found.")

    output_path = Path(args.output) if args.output else resolve_warning_trace_receipt_output_path(
        root=args.root,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
    )
    result = write_daily_warning_trace_receipt(
        trace_paths=trace_files,
        output_path=output_path,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
        include_fixtures=bool(args.include_fixtures),
        lease_hold_warning_ms=args.lease_hold_warning_ms,
        provider_queue_wait_warning_ms=args.provider_queue_wait_warning_ms,
    )
    print(
        "warning trace receipt written: "
        f"{result['output_path']} clusters={result['cluster_count']} "
        f"records={result['record_count']} trace_files={result['trace_file_count']} "
        f"timezone={result['timezone']} include_fixtures={result['include_fixtures']}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
