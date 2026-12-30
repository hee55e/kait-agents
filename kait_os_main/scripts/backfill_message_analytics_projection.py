"""Populate ``chat_messages`` analytics projection columns for existing rows.

Rows written before the projection existed — or under an older classification
vocabulary — carry a NULL or stale ``analytics_rules_version``. The dashboard detects
that in the same pass it reads the values and falls back to deriving from metadata, so
running this script is a performance repair, never a correctness prerequisite.

The projection is computed with the SAME SQL the reader would otherwise use, so the
stored value is by construction the value the derivation produces. Work proceeds in
primary-key batches with a commit per batch: the statement never holds a long
transaction, and re-running resumes where it stopped.

The batched statements themselves live in
``services/system/projection_self_heal.py`` — the scheduled self-heal job runs the
same ones, so this script is the MANUAL entry point to a shared repair, not a
separate implementation that could drift.

Usage:
    python -m kait_os_main.scripts.backfill_message_analytics_projection --batch-size 5000
    python -m kait_os_main.scripts.backfill_message_analytics_projection --user-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import os
from time import perf_counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from kait_os_main.core.common.message_analytics_projection import (
    ANALYTICS_PROJECTION_RULES_VERSION,
)
from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.projection_self_heal import (
    backfill_message_projection,
    build_message_projection_stale_where_sql,
)


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for the analytics projection backfill")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    engine = create_async_engine(_resolve_database_url(args.database_url), echo=False)
    dialect = "sqlite" if engine.dialect.name == "sqlite" else "postgresql"
    batch_size = max(1, int(args.batch_size))

    print(f"rules_version={ANALYTICS_PROJECTION_RULES_VERSION} batch_size={batch_size}")
    started = perf_counter()
    async with engine.connect() as conn:
        remaining_sql = (
            "SELECT COUNT(*) FROM chat_messages cm "
            f"WHERE {build_message_projection_stale_where_sql(alias='cm')}"
            + (" AND cm.user_id = :user_id" if args.user_id else "")
        )
        remaining_params: dict[str, object] = {
            "rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
        }
        if args.user_id:
            remaining_params["user_id"] = args.user_id
        remaining = int((await conn.execute(text(remaining_sql), remaining_params)).scalar() or 0)
        print(f"rows needing projection: {remaining:,}")

        def _print_batch(written: int, total_so_far: int, elapsed_ms: float) -> None:
            print(
                f"  +{written:,} (total {total_so_far:,}/{remaining:,}) {elapsed_ms:.0f} ms",
                flush=True,
            )

        total = await backfill_message_projection(
            conn,
            dialect=dialect,
            batch_size=batch_size,
            max_rows=max(0, int(args.max_rows)),
            user_id=args.user_id or None,
            on_batch=_print_batch,
        )
        if args.max_rows and total >= args.max_rows:
            print(f"stopping at --max-rows {args.max_rows:,}")

    await engine.dispose()
    print(f"done: {total:,} rows in {perf_counter() - started:.1f} s")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill chat_messages analytics projection")
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--batch-size", dest="batch_size", type=int, default=5000)
    parser.add_argument("--max-rows", dest="max_rows", type=int, default=0)
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
