from __future__ import annotations

import argparse
import asyncio
import json
import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.token_ledger_backfill_service import get_token_ledger_backfill_service


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for token ledger backfill")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    service = get_token_ledger_backfill_service()

    async with session_factory() as session:
        report = await service.run(
            db=session,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            user_id=UUID(args.user_id) if args.user_id else None,
        )
        if not args.dry_run:
            await session.commit()

    await engine.dispose()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill token_ledger from chat_messages metadata")
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--batch-size", dest="batch_size", type=int, default=200)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
