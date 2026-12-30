from __future__ import annotations

import argparse
import asyncio
import json
import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from kait_os_main.core.corpus.projection_reconciliation import reconcile_corpus_projection_work
from kait_os_main.db_models.database import DATABASE_URL


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for corpus projection reconciliation")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with session_factory() as session:
            report = await reconcile_corpus_projection_work(
                session,
                user_id=UUID(args.user_id) if args.user_id else None,
                processor_id=UUID(args.processor_id) if args.processor_id else None,
                limit=args.limit,
            )
            await session.commit()
    finally:
        await engine.dispose()

    print(
        json.dumps(
            {
                "scanned": report.scanned,
                "completed": report.completed,
                "failed": report.failed,
                "skipped": report.skipped,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if report.failed == 0 else 2


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Retry bounded pending corpus search-projection work"
    )
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--processor-id", dest="processor_id", default=None)
    parser.add_argument("--limit", dest="limit", type=int, default=100)
    parser.add_argument(
        "--all-users",
        dest="all_users",
        action="store_true",
        help="Allow an intentionally global reconciliation batch",
    )
    args = parser.parse_args()
    if args.limit < 1 or args.limit > 1000:
        parser.error("--limit must be between 1 and 1000")
    if not args.user_id and not args.processor_id and not args.all_users:
        parser.error("provide --user-id/--processor-id or explicitly pass --all-users")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
