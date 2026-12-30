"""세션 턴 벡터 전량 백필 — 명시 호출.

턴 저장 경로는 신규/변경 턴만 임베딩한다. 그래서 이 기능이 켜지기 전에 쌓인
턴은 영원히 0벡터로 남고, 세션 스코프 검색은 그 구간을 못 본다. 레포 코드
백필(`backfill_repo_code_vectors.py`)과 같은 이유로 이 경로는 자동화하지
않는다: 턴 저장이 히스토리 전체를 재임베딩하면 안 된다.

원천은 `session_turn_search_documents`다. 그 행은 이미 투영 결과이고
`build_session_turn_embedding_text`/`_metadata`가 읽는 속성을 전부 갖고
있어서 별도 변환 계층을 두지 않는다. 다만 ORM 인스턴스를 세션 밖으로
끌고 나가면 DetachedInstanceError가 나므로, 읽는 즉시 값만 복사한다.

사용:
    venv\\Scripts\\python.exe scripts/backfill_session_turn_vectors.py [--batch 64]
        [--user-id UUID] [--ai-instance-id UUID] [--limit N] [--dry-run]
        [--missing-only]

``--missing-only`` embeds only rows whose document_key has no vector yet.
Measured 2026-12-22: 1,151 of 18,564 rows were missing (12-08..12-22); a full
pass would re-embed 17,413 vectors that already exist.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from types import SimpleNamespace
from uuid import UUID

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from kait_os_main.core.common.session_turn_search_embedding import (  # noqa: E402
    index_session_turn_search_embeddings,
    session_turn_collection_name,
    session_turn_embedding_stats,
)
from kait_os_main.db_models.database import DATABASE_URL  # noqa: E402
from kait_os_main.db_models.session_turn_search import SessionTurnSearchDocument as Doc  # noqa: E402

# The metadata builder reads these attribute names. Keeping the list explicit
# means a future column rename fails here instead of silently dropping a filter
# from every vector written by this script.
_PROJECTION_FIELDS = (
    "document_key",
    "user_id",
    "session_id",
    "ai_instance_id",
    "turn_id",
    "execution_id",
    "trace_key",
    "anchor_message_timestamp",
    "sender_types",
    "tools_used",
    "has_tool_activity",
    "search_text",
)


def _to_projection(row: Doc) -> SimpleNamespace:
    """Copy the fields the embedding layer reads, while the session is open."""
    return SimpleNamespace(**{name: getattr(row, name, None) for name in _PROJECTION_FIELDS})


async def _existing_vector_ids() -> set[str]:
    """IDs already present in the session-turn collection.

    ``include=[]`` keeps this id-only: fetching embeddings for 17k rows would
    pull 17k x 4096 floats for a set membership test.
    """
    from kait_os_main.core.common.session_turn_search_embedding import _get_session_turn_store

    store = await _get_session_turn_store()

    def _ids() -> set[str]:
        store._ensure_initialized()
        count = int(store._collection.count())
        got = store._collection.get(include=[], limit=count + 10)
        return set(got.get("ids") or [])

    return await store._run_in_executor(_ids)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill session turn vectors from session_turn_search_documents")
    parser.add_argument("--batch", type=int, default=64, help="rows per embedding call (default 64)")
    parser.add_argument("--user-id", default=None, help="only this user's rows")
    parser.add_argument("--ai-instance-id", default=None, help="only this AI instance's rows")
    parser.add_argument("--limit", type=int, default=0, help="stop after N rows (0 = all)")
    parser.add_argument("--dry-run", action="store_true", help="count rows and exit without embedding")
    parser.add_argument(
        "--missing-only",
        action="store_true",
        help="embed only rows whose document_key has no vector yet",
    )
    args = parser.parse_args()

    engine = create_async_engine(DATABASE_URL, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    where = []
    if args.user_id:
        where.append(Doc.user_id == UUID(args.user_id))
    if args.ai_instance_id:
        where.append(Doc.ai_instance_id == UUID(args.ai_instance_id))

    async with session_factory() as db:
        count_stmt = select(func.count()).select_from(Doc)
        for condition in where:
            count_stmt = count_stmt.where(condition)
        total_rows = int(await db.scalar(count_stmt) or 0)
        target = min(total_rows, args.limit) if args.limit else total_rows
        print(f"collection={session_turn_collection_name()} rows={total_rows} target={target} batch={args.batch}", flush=True)

        if args.dry_run:
            print("DRY RUN — nothing embedded", flush=True)
            await engine.dispose()
            return 0
        if not target:
            print("nothing to do", flush=True)
            await engine.dispose()
            return 1

        before = await session_turn_embedding_stats()
        print(f"before: {before}", flush=True)

        missing_keys: list[str] | None = None
        if args.missing_only:
            existing = await _existing_vector_ids()
            key_stmt = select(Doc.document_key).order_by(Doc.document_key)
            for condition in where:
                key_stmt = key_stmt.where(condition)
            all_keys = [str(key) for (key,) in (await db.execute(key_stmt)).all()]
            missing_keys = [key for key in all_keys if key not in existing]
            target = min(len(missing_keys), args.limit) if args.limit else len(missing_keys)
            print(
                f"missing_only: existing={len(existing)} missing={len(missing_keys)} target={target}",
                flush=True,
            )
            if not target:
                print("nothing to do", flush=True)
                await engine.dispose()
                return 1

        started = time.monotonic()
        written = 0
        seen = 0

        def _report() -> None:
            elapsed = time.monotonic() - started
            rate = seen / elapsed if elapsed else 0
            eta = (target - seen) / rate if rate else 0
            print(
                f"[{seen}/{target}] written={written} elapsed={elapsed:.0f}s rate={rate:.1f}/s eta={eta:.0f}s",
                flush=True,
            )

        if missing_keys is not None:
            # Missing-only: the gap is a small subset (1,151 of 18,564 measured
            # 2026-12-22), so key the select by the missing keys directly rather
            # than walking every row to skip most of them.
            for offset in range(0, target, args.batch):
                chunk = missing_keys[offset : offset + args.batch]
                async with session_factory() as db:
                    rows = (
                        await db.execute(select(Doc).where(Doc.document_key.in_(chunk)))
                    ).scalars().all()
                batch = [_to_projection(row) for row in rows]
                if not batch:
                    continue
                try:
                    count = await index_session_turn_search_embeddings(batch)
                except Exception as error:  # noqa: BLE001 - keep the pass going, report the batch
                    print(f"batch at {chunk[0]} FAILED {type(error).__name__}: {error}", flush=True)
                    seen += len(batch)
                    continue
                written += count
                seen += len(batch)
                _report()
        else:
            # Keyset pagination on the primary key keeps memory flat and avoids the
            # OFFSET drift that a concurrent turn-save would otherwise introduce.
            last_key = None
            while seen < target:
                take = min(args.batch, target - seen)
                stmt = select(Doc).order_by(Doc.document_key).limit(take)
                for condition in where:
                    stmt = stmt.where(condition)
                if last_key is not None:
                    stmt = stmt.where(Doc.document_key > last_key)

                async with session_factory() as db:
                    rows = (await db.execute(stmt)).scalars().all()
                    if not rows:
                        break
                    last_key = rows[-1].document_key
                    batch = [_to_projection(row) for row in rows]

                try:
                    count = await index_session_turn_search_embeddings(batch)
                except Exception as error:  # noqa: BLE001 - keep the pass going, report the batch
                    print(f"batch at {last_key} FAILED {type(error).__name__}: {error}", flush=True)
                    seen += len(batch)
                    continue

                written += count
                seen += len(batch)
                _report()

    after = await session_turn_embedding_stats()
    print(f"after: {after}", flush=True)
    print(f"DONE written={written} seen={seen} total_elapsed={time.monotonic() - started:.0f}s", flush=True)
    await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
