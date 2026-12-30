"""Build a stream cutoff diagnostic report from KAIT runtime traces.

Examples:
    python -m kait_os_main.scripts.diagnose_stream_cutoffs --date 2026-05-02 --timezone Asia/Seoul
    python -m kait_os_main.scripts.diagnose_stream_cutoffs --json
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Sequence

from kait_os_main.core.common.observability.stream_cutoff_diagnostics import (
    diagnose_latest_stream_cutoff_receipt,
    diagnose_stream_cutoff_trace_files,
    write_stream_cutoff_report,
)


def _parse_date(raw_value: str | None) -> date | None:
    if not raw_value:
        return None
    return date.fromisoformat(raw_value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diagnose provider/runtime stream cutoff evidence from JSONL traces.")
    parser.add_argument("--trace", action="append", dest="traces", default=[], help="Trace JSONL file path. May be repeated. Defaults to runtime trace files.")
    parser.add_argument("--root", default=None, help="KAIT runtime root. Defaults to cwd / KAIT runtime resolution.")
    parser.add_argument("--date", default=None, help="Receipt date (YYYY-MM-DD) in the selected timezone.")
    parser.add_argument("--timezone", default="Asia/Seoul", help="Timezone for date filtering. Default: Asia/Seoul.")
    parser.add_argument("--limit", type=int, default=20, help="Maximum recent rows to print. Default: 20.")
    parser.add_argument("--output", default=None, help="Optional Markdown output path.")
    parser.add_argument("--include-fixtures", action="store_true", help="Include synthetic/test-like provider rows. Default excludes them.")
    parser.add_argument(
        "--one-line",
        action="store_true",
        help="Print one latest-cutoff receipt: last upstream event, socket close, terminal event, transcript, Studio status.",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON instead of Markdown.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    target_date = _parse_date(args.date)
    traces = [Path(path) for path in args.traces] or None

    if args.one_line:
        result = diagnose_latest_stream_cutoff_receipt(
            trace_paths=traces,
            root=args.root,
            target_date=target_date,
            timezone_name=args.timezone,
            include_fixtures=args.include_fixtures,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result["receipt"])
        return 0

    if args.output:
        result = write_stream_cutoff_report(
            output_path=Path(args.output),
            trace_paths=traces,
            root=args.root,
            target_date=target_date,
            timezone_name=args.timezone,
            limit=args.limit,
            include_fixtures=args.include_fixtures,
        )
    else:
        result = diagnose_stream_cutoff_trace_files(
            trace_paths=traces,
            root=args.root,
            target_date=target_date,
            timezone_name=args.timezone,
            limit=args.limit,
            include_fixtures=args.include_fixtures,
        )

    if args.json:
        print(json.dumps({key: value for key, value in result.items() if key != "markdown"}, ensure_ascii=False, indent=2))
    else:
        print(result["markdown"], end="")
        if args.output:
            print(f"\nWrote: {result['output_path']}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())
