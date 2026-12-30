from __future__ import annotations

import argparse
import asyncio
import json
import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.corpus_search_backfill_service import get_corpus_search_backfill_service


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for corpus search backfill")
    return candidate


async def _run(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    service = get_corpus_search_backfill_service()
    dry_run = not bool(args.write)

    async with session_factory() as session:
        report = await service.run(
            db=session,
            batch_size=args.batch_size,
            dry_run=dry_run,
            user_id=UUID(args.user_id) if args.user_id else None,
            processor_id=UUID(args.processor_id) if args.processor_id else None,
            kind=args.kind,
            path_prefix=args.path_prefix,
            projection_scope=args.projection_scope,
            include_dirs=not args.exclude_dirs,
            include_tags=not args.exclude_tags,
        )
        if not dry_run:
            await session.commit()

    await engine.dispose()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill derived corpus_search_documents from NeuralImprint rows"
    )
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--processor-id", dest="processor_id", default=None)
    parser.add_argument("--kind", dest="kind", choices=["all", "knowledge", "memory", "other"], default="all")
    parser.add_argument("--path-prefix", dest="path_prefix", default=None)
    parser.add_argument("--projection-scope", dest="projection_scope", choices=["all", "content", "index", "none", "visible", "hidden"], default="all")
    parser.add_argument("--exclude-dirs", dest="exclude_dirs", action="store_true", help="Do not materialize folder nodes")
    parser.add_argument("--exclude-tags", dest="exclude_tags", action="store_true", help="Do not materialize tag nodes")
    parser.add_argument("--batch-size", dest="batch_size", type=int, default=500)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Explicit no-op preview mode (default)")
    parser.add_argument("--write", dest="write", action="store_true", help="Actually upsert derived search documents")
    parser.add_argument("--all-users", dest="all_users", action="store_true", help="Allow an intentionally global run")
    args = parser.parse_args()
    if args.write and args.dry_run:
        parser.error("--write and --dry-run are mutually exclusive")
    if not args.user_id and not args.processor_id and not args.all_users:
        parser.error("provide --user-id/--processor-id or explicitly pass --all-users")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
