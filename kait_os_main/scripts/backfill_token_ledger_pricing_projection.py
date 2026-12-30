"""Populate ``token_ledger`` pricing-projection columns for existing rows.

Rows written before the projection existed — or under an older partition
vocabulary — carry a NULL or stale ``pricing_rules_version``. The dashboard's
model-cost reader detects that in the same pass it reads the values, prices those
rows at the base rate and DISCLOSES the count, so running this script is a
precision-and-performance repair, never a correctness prerequisite.

Each row's projection is computed with ``build_token_ledger_pricing_projection`` —
the exact function the live write path stamps with — so a backfilled row and a
freshly written row can never disagree. Work proceeds in keyset batches over
``ledger_id`` with a commit per batch: re-running resumes cleanly, and rows whose
partition is UNRESOLVABLE (an ``iterations`` array that does not reconcile) still
advance the cursor — they keep a NULL rules version by design and must not trap
the scan in a loop.

The batched statements themselves live in
``services/system/projection_self_heal.py`` — the scheduled self-heal job runs the
same ones, so this script is the MANUAL entry point to a shared repair, not a
separate implementation that could drift.

After a large backfill run ``VACUUM (ANALYZE) token_ledger`` — the chat_messages
projection backfill measured index-only scans breaking without it. (The scheduled
self-heal job does this automatically; this manual entry point leaves it to you.)

Usage:
    python -m kait_os_main.scripts.backfill_token_ledger_pricing_projection --batch-size 2000
    python -m kait_os_main.scripts.backfill_token_ledger_pricing_projection --user-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import os
from time import perf_counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from kait_os_main.core.common.token_ledger_pricing_projection import (
    TOKEN_LEDGER_PRICING_RULES_VERSION,
)
from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.projection_self_heal import (
    backfill_ledger_projection,
    build_ledger_projection_stale_where_sql,
)


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for the ledger pricing projection backfill")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    engine = create_async_engine(_resolve_database_url(args.database_url), echo=False)
    batch_size = max(1, int(args.batch_size))

    print(f"rules_version={TOKEN_LEDGER_PRICING_RULES_VERSION} batch_size={batch_size}")
    started = perf_counter()
    async with engine.connect() as conn:
        remaining_sql = (
            "SELECT COUNT(*) FROM token_ledger tl "
            f"WHERE {build_ledger_projection_stale_where_sql(alias='tl')}"
            + (" AND tl.user_id = :user_id" if args.user_id else "")
        )
        remaining_params: dict[str, object] = {
            "rules_version": TOKEN_LEDGER_PRICING_RULES_VERSION,
        }
        if args.user_id:
            remaining_params["user_id"] = args.user_id
        remaining = int((await conn.execute(text(remaining_sql), remaining_params)).scalar() or 0)
        print(f"rows needing projection: {remaining:,}")

        def _print_batch(written: int, total_so_far: int, unresolved_so_far: int, elapsed_ms: float) -> None:
            print(
                f"  +{written:,} (total {total_so_far:,}/{remaining:,}, "
                f"unresolved {unresolved_so_far:,}) {elapsed_ms:.0f} ms",
                flush=True,
            )

        total, unresolved = await backfill_ledger_projection(
            conn,
            is_postgres=engine.dialect.name == "postgresql",
            batch_size=batch_size,
            max_rows=max(0, int(args.max_rows)),
            user_id=args.user_id or None,
            on_batch=_print_batch,
        )
        if args.max_rows and total >= args.max_rows:
            print(f"stopping at --max-rows {args.max_rows:,}")

    await engine.dispose()
    print(
        f"done: {total:,} rows in {perf_counter() - started:.1f} s "
        f"({unresolved:,} marked unresolvable THIS RUN; previously marked rows are "
        f"skipped by design — the reader discloses every unresolved row either way)"
    )
    print("reminder: run VACUUM (ANALYZE) token_ledger; after a large backfill")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill token_ledger pricing projection")
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--batch-size", dest="batch_size", type=int, default=2000)
    parser.add_argument("--max-rows", dest="max_rows", type=int, default=0)
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
