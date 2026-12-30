"""Build a prompt-cache receipt from ``llm.cache.invocation`` JSONL traces.

The receipt is derived evidence only: it reports cache-read ratios per call path
(first call vs tool loop), cold calls, and first calls whose shared prefix broke.

Examples:
    python -m kait_os_main.scripts.build_prompt_cache_receipt --date 2026-12-17 --timezone Asia/Seoul
    python -m kait_os_main.scripts.build_prompt_cache_receipt --previous-day
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Sequence

from kait_os_main.core.common.observability.cache_receipt import (
    COLD_RATIO_THRESHOLD,
    resolve_cache_receipt_output_path,
    write_cache_receipt,
)
from kait_os_main.core.common.observability.warning_trace_clusters import (
    resolve_default_warning_trace_files,
    resolve_warning_trace_receipt_timezone,
)


def _parse_date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def _resolve_receipt_date(*, all_dates: bool, explicit_date: str | None, previous_day: bool, timezone_name: str | None) -> date | None:
    if all_dates:
        if explicit_date or previous_day:
            raise ValueError("--all-dates cannot be combined with --date or --previous-day")
        return None
    parsed = _parse_date(explicit_date)
    if parsed is not None:
        if previous_day:
            raise ValueError("--date and --previous-day cannot be combined")
        return parsed
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = datetime.now(receipt_tz).date()
    return day - timedelta(days=1) if previous_day else day


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-file", action="append", default=[], help="JSONL trace file. Can be passed multiple times.")
    parser.add_argument("--root", help="KAIT repository/runtime root. Defaults to KAIT_ROOT or nearest parent.")
    parser.add_argument("--timezone", default=None, help="Receipt timezone, e.g. UTC or Asia/Seoul.")
    parser.add_argument("--date", help="Receipt date in YYYY-MM-DD. Defaults to today in selected timezone.")
    parser.add_argument("--previous-day", action="store_true", help="Use yesterday in the selected timezone.")
    parser.add_argument("--all-dates", action="store_true", help="Do not filter records by date.")
    parser.add_argument("--include-fixtures", action="store_true", help="Include test/fixture-like records.")
    parser.add_argument(
        "--cold-threshold",
        type=float,
        default=COLD_RATIO_THRESHOLD,
        help="Cache-read ratio below which an invocation counts as cold. Defaults to 0.6.",
    )
    parser.add_argument("--output", help="Markdown receipt path. Defaults under .kait-runtime/evidence/receipts/performance/.")
    parser.add_argument("--json-output", help="JSON receipt path. Defaults to the Markdown output path with .json suffix.")
    return parser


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
        trace_files = resolve_default_warning_trace_files(root=args.root, receipt_date=receipt_date, timezone_name=args.timezone)
    if not trace_files:
        parser.error("No trace files provided and no KAIT runtime trace files were found.")

    output_path = Path(args.output) if args.output else resolve_cache_receipt_output_path(
        root=args.root,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
    )
    result = write_cache_receipt(
        trace_paths=trace_files,
        output_path=output_path,
        json_output_path=args.json_output,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
        include_fixtures=bool(args.include_fixtures),
        cold_threshold=float(args.cold_threshold),
    )
    summary = result.get("summary") or {}
    print(
        "prompt cache receipt written: "
        f"{result['output_path']} json={result['json_output_path']} "
        f"invocations={summary.get('invocation_count')} cold={summary.get('cold_count')} "
        f"cache_ratio={summary.get('cache_ratio')}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
