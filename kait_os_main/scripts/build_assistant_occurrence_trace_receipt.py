"""Build one bounded assistant occurrence trace receipt from existing owner facts.

Examples:
    python -m kait_os_main.scripts.build_assistant_occurrence_trace_receipt \
        --execution-id 11111111-1111-1111-1111-111111111111 \
        --assistant-boundary-id 22222222-2222-2222-2222-222222222222

    python -m kait_os_main.scripts.build_assistant_occurrence_trace_receipt \
        --execution-id 11111111-1111-1111-1111-111111111111 \
        --recursion-occurrence-group group_abc_3 \
        --recursion-occurrence-index 1 \
        --output .kait-runtime/evidence/receipts/reliability/occurrence.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Sequence
from uuid import UUID


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execution-id", required=True, help="Exact execution UUID.")
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument(
        "--assistant-boundary-id",
        help="Canonical assistant generation boundary identity.",
    )
    selector.add_argument(
        "--recursion-occurrence-group",
        help="Exact recursion occurrence group identity.",
    )
    parser.add_argument(
        "--recursion-occurrence-index",
        type=int,
        help="Optional exact row index inside the recursion occurrence group.",
    )
    parser.add_argument(
        "--trace-file",
        action="append",
        default=[],
        help="Explicit observability JSONL. Can be repeated; defaults to the current launcher run trace.",
    )
    parser.add_argument(
        "--root",
        help="KAIT repository/runtime root. Defaults to KAIT_ROOT or nearest runtime root.",
    )
    parser.add_argument(
        "--output",
        help="Optional JSON output path. Stdout always receives the receipt.",
    )
    return parser


async def _build_receipt(args: argparse.Namespace) -> dict:
    from kait_os_main.core.common.observability.assistant_occurrence_trace_loader import (
        load_assistant_occurrence_trace_receipt,
    )
    from kait_os_main.db_models.database import AsyncSessionLocal, dispose_database_engine

    try:
        async with AsyncSessionLocal(purpose="maintenance") as db:
            return await load_assistant_occurrence_trace_receipt(
                db,
                execution_id=UUID(str(args.execution_id)),
                assistant_boundary_id=args.assistant_boundary_id,
                recursion_occurrence_group=args.recursion_occurrence_group,
                recursion_occurrence_index=args.recursion_occurrence_index,
                root=args.root,
                trace_paths=args.trace_file or (),
            )
    finally:
        await dispose_database_engine()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.assistant_boundary_id and args.recursion_occurrence_index is not None:
        parser.error("--recursion-occurrence-index requires --recursion-occurrence-group")
    if args.recursion_occurrence_index is not None and args.recursion_occurrence_index < 0:
        parser.error("--recursion-occurrence-index must be non-negative")
    try:
        receipt = asyncio.run(_build_receipt(args))
    except (ValueError, LookupError, RuntimeError) as exc:
        parser.error(str(exc))

    serialized = json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
