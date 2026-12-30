from __future__ import annotations

import argparse
import asyncio
import json
import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.session_turn_search_backfill_service import (
    get_session_turn_search_backfill_service,
)


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for session turn search backfill")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    service = get_session_turn_search_backfill_service()
    dry_run = not bool(args.write)

    async with session_factory() as session:
        report = await service.run(
            db=session,
            batch_size=args.batch_size,
            dry_run=dry_run,
            user_id=UUID(args.user_id) if args.user_id else None,
            session_id=UUID(args.session_id) if args.session_id else None,
            include_user_only=args.include_user_only,
        )
        if not dry_run:
            await session.commit()

    await engine.dispose()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill derived session_turn_search_documents from projected chat_messages rows"
    )
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--session-id", dest="session_id", default=None)
    parser.add_argument("--batch-size", dest="batch_size", type=int, default=500)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Explicit no-op preview mode (default)")
    parser.add_argument("--write", dest="write", action="store_true", help="Actually upsert derived search documents")
    parser.add_argument("--all-users", dest="all_users", action="store_true", help="Allow an intentionally global run")
    parser.add_argument(
        "--include-user-only", action="store_true",
        help="Include superseded user inputs in a repair scoped to both --user-id and --session-id",
    )
    args = parser.parse_args()
    if args.include_user_only and (not args.user_id or not args.session_id or args.all_users):
        parser.error("--include-user-only requires both --user-id and --session-id, without --all-users")
    if args.write and args.dry_run:
        parser.error("--write and --dry-run are mutually exclusive")
    if not args.user_id and not args.session_id and not args.all_users:
        parser.error("provide --user-id/--session-id or explicitly pass --all-users")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
