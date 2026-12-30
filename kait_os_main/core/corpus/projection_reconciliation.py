from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.corpus_search_projection import (
    delete_corpus_search_projection,
    upsert_corpus_search_projection,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.corpus import CorpusProjectionWorkItem

logger = logging.getLogger(__name__)

ProjectionOperation = Literal["upsert", "delete"]


@dataclass(frozen=True, slots=True)
class ProjectionReconciliationReport:
    scanned: int
    completed: int
    failed: int
    skipped: int


def _corpus_projection_enqueue_lock_key(
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    operation: ProjectionOperation,
) -> str:
    """Stable transaction-lock namespace for one pending search-work scope."""
    return f"corpus_projection_enqueue:{user_id}:{processor_id}:{imprint_id}:search:{operation}:pending"


async def _lock_corpus_projection_enqueue_scopes(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
    operation: ProjectionOperation,
) -> bool:
    """Serialize pending lookup+insert per exact PostgreSQL work scope."""
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    dialect_name = str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
    if dialect_name not in {"postgresql", "postgres"}:
        return False

    isolation_result = await db.execute(text("SHOW transaction_isolation"))
    isolation_level = str(isolation_result.scalar_one() or "").strip().lower().replace("_", " ")
    if isolation_level != "read committed":
        raise RuntimeError(
            "Corpus projection enqueue advisory-lock deduplication requires "
            f"PostgreSQL READ COMMITTED isolation, got {isolation_level or 'unknown'}"
        )

    lock_keys = sorted(
        _corpus_projection_enqueue_lock_key(
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            operation=operation,
        )
        for imprint_id in set(imprint_ids)
    )
    for lock_key in lock_keys:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": lock_key},
        )
        held_result = await db.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_locks "
                "WHERE locktype = 'advisory' "
                "AND pid = pg_backend_pid() "
                "AND granted "
                "AND classid = ((hashtextextended(:lock_key, 0) >> 32) & 4294967295)::oid "
                "AND objid = (hashtextextended(:lock_key, 0) & 4294967295)::oid "
                "AND objsubid = 1"
                ")"
            ),
            {"lock_key": lock_key},
        )
        if held_result.scalar_one() is not True:
            raise RuntimeError(
                "Corpus projection enqueue advisory lock did not persist across statements; "
                "PostgreSQL AUTOCOMMIT or an equivalent unsafe transaction mode is unsupported"
            )
    return bool(lock_keys)


async def enqueue_corpus_projection_work(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
    operation: ProjectionOperation,
    source_surface: str,
    reason: str | None = None,
) -> list[CorpusProjectionWorkItem]:
    """Persist recoverable projection work in the caller's authoritative transaction."""
    unique_ids = list(dict.fromkeys(imprint_id for imprint_id in imprint_ids if isinstance(imprint_id, UUID)))
    if not unique_ids:
        return []

    # PostgreSQL transactions for the same pending-work scope must not race through
    # select-then-insert and create duplicates. Exact-scope locks are acquired in
    # deterministic order and live until caller commit/rollback; unrelated imprints
    # and operations remain concurrent. Non-PostgreSQL test/dev dialects keep the
    # historical best-effort lookup contract because advisory locks are unavailable.
    await _lock_corpus_projection_enqueue_scopes(
        db,
        user_id=user_id,
        processor_id=processor_id,
        imprint_ids=unique_ids,
        operation=operation,
    )

    result = await db.execute(
        select(CorpusProjectionWorkItem).where(
            CorpusProjectionWorkItem.user_id == user_id,
            CorpusProjectionWorkItem.processor_id == processor_id,
            CorpusProjectionWorkItem.imprint_id.in_(unique_ids),
            CorpusProjectionWorkItem.projection_type == "search",
            CorpusProjectionWorkItem.operation == operation,
            CorpusProjectionWorkItem.status == "pending",
        )
    )
    existing_by_imprint_id = {
        work_item.imprint_id: work_item
        for work_item in result.scalars().all()
        if isinstance(work_item.imprint_id, UUID)
    }

    work_items: list[CorpusProjectionWorkItem] = []
    for imprint_id in unique_ids:
        existing = existing_by_imprint_id.get(imprint_id)
        if existing is not None:
            payload = dict(existing.payload or {})
            payload.update({"source_surface": source_surface, "reason": reason})
            existing.payload = payload
            existing.updated_at = datetime.now(timezone.utc)
            work_items.append(existing)
            continue
        work_item = CorpusProjectionWorkItem(
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            projection_type="search",
            operation=operation,
            status="pending",
            payload={"source_surface": source_surface, "reason": reason},
        )
        db.add(work_item)
        work_items.append(work_item)
    await db.flush()
    return work_items


async def mark_corpus_projection_work_completed(
    db: AsyncSession,
    *,
    work_items: list[CorpusProjectionWorkItem],
) -> None:
    now = datetime.now(timezone.utc)
    for work_item in work_items:
        work_item.status = "completed"
        work_item.last_error = None
        work_item.completed_at = now
        work_item.updated_at = now
    if work_items:
        await db.flush()


async def complete_corpus_projection_work_by_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
    operation: ProjectionOperation,
) -> int:
    """Complete pending work by durable scope after a later adapter projection succeeds."""
    unique_ids = list(dict.fromkeys(imprint_id for imprint_id in imprint_ids if isinstance(imprint_id, UUID)))
    if not unique_ids:
        return 0
    result = await db.execute(
        select(CorpusProjectionWorkItem).where(
            CorpusProjectionWorkItem.user_id == user_id,
            CorpusProjectionWorkItem.processor_id == processor_id,
            CorpusProjectionWorkItem.imprint_id.in_(unique_ids),
            CorpusProjectionWorkItem.projection_type == "search",
            CorpusProjectionWorkItem.operation == operation,
            CorpusProjectionWorkItem.status == "pending",
        )
    )
    work_items = list(result.scalars().all())
    await mark_corpus_projection_work_completed(db, work_items=work_items)
    return len(work_items)


async def mark_corpus_projection_work_failed(
    db: AsyncSession,
    *,
    work_items: list[CorpusProjectionWorkItem],
    error: Exception | str,
) -> None:
    message = str(error)
    now = datetime.now(timezone.utc)
    for work_item in work_items:
        work_item.status = "pending"
        work_item.attempts = int(work_item.attempts or 0) + 1
        work_item.last_error = message[:4000]
        work_item.updated_at = now
    if work_items:
        await db.flush()


async def mark_corpus_projection_work_failed_by_ids(
    db: AsyncSession,
    *,
    work_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
    error: Exception | str,
) -> int:
    """Reload pending work after a failed savepoint before recording retry evidence."""
    unique_ids = list(dict.fromkeys(work_id for work_id in work_ids if isinstance(work_id, UUID)))
    if not unique_ids:
        return 0
    result = await db.execute(
        select(CorpusProjectionWorkItem).where(
            CorpusProjectionWorkItem.work_id.in_(unique_ids),
            CorpusProjectionWorkItem.status == "pending",
        )
    )
    work_items = list(result.scalars().all())
    await mark_corpus_projection_work_failed(db, work_items=work_items, error=error)
    return len(work_items)


async def reconcile_corpus_projection_work(
    db: AsyncSession,
    *,
    user_id: UUID | None = None,
    processor_id: UUID | None = None,
    limit: int = 100,
) -> ProjectionReconciliationReport:
    """Retry pending search projection work. Caller owns commit/rollback."""
    statement = (
        select(CorpusProjectionWorkItem)
        .where(
            CorpusProjectionWorkItem.projection_type == "search",
            CorpusProjectionWorkItem.status == "pending",
        )
        .order_by(CorpusProjectionWorkItem.created_at.asc())
        .limit(max(1, min(int(limit or 100), 1000)))
    )
    if user_id is not None:
        statement = statement.where(CorpusProjectionWorkItem.user_id == user_id)
    if processor_id is not None:
        statement = statement.where(CorpusProjectionWorkItem.processor_id == processor_id)

    result = await db.execute(statement)
    work_items = list(result.scalars().all())
    completed = 0
    failed = 0
    skipped = 0

    stable_work = [
        (
            work_item,
            work_item.work_id,
            work_item.user_id,
            work_item.processor_id,
            work_item.imprint_id,
            work_item.operation,
        )
        for work_item in work_items
    ]
    reload_remaining = False
    for initial_work_item, work_id, work_user_id, work_processor_id, imprint_id, operation in stable_work:
        work_item = initial_work_item
        if reload_remaining:
            refreshed = await db.execute(
                select(CorpusProjectionWorkItem).where(
                    CorpusProjectionWorkItem.work_id == work_id,
                    CorpusProjectionWorkItem.status == "pending",
                )
            )
            pending_rows = list(refreshed.scalars().all())
            if not pending_rows:
                skipped += 1
                continue
            work_item = pending_rows[0]
        try:
            # Derived projection SQL can abort a PostgreSQL transaction. Isolate each
            # delivery attempt in a savepoint so retry evidence remains writable.
            async with db.begin_nested():
                if imprint_id is None:
                    await mark_corpus_projection_work_completed(db, work_items=[work_item])
                    skipped += 1
                    continue
                if operation == "delete":
                    await delete_corpus_search_projection(
                        db,
                        user_id=work_user_id,
                        processor_id=work_processor_id,
                        imprint_ids=[imprint_id],
                    )
                elif operation == "upsert":
                    imprint = await crud_corpus.get_imprint_scoped(
                        db,
                        user_id=work_user_id,
                        processor_id=work_processor_id,
                        imprint_id=imprint_id,
                    )
                    if imprint is None:
                        await delete_corpus_search_projection(
                            db,
                            user_id=work_user_id,
                            processor_id=work_processor_id,
                            imprint_ids=[imprint_id],
                        )
                    else:
                        await upsert_corpus_search_projection(db, imprint=imprint)
                else:
                    raise ValueError(f"Unsupported corpus projection operation: {operation}")

                await mark_corpus_projection_work_completed(db, work_items=[work_item])
            completed += 1
        except Exception as exc:
            logger.warning("Corpus projection reconciliation failed for %s: %s", work_id, exc)
            await mark_corpus_projection_work_failed_by_ids(db, work_ids=[work_id], error=exc)
            failed += 1
            reload_remaining = True

    return ProjectionReconciliationReport(
        scanned=len(work_items),
        completed=completed,
        failed=failed,
        skipped=skipped,
    )


__all__ = [
    "ProjectionOperation",
    "ProjectionReconciliationReport",
    "enqueue_corpus_projection_work",
    "mark_corpus_projection_work_completed",
    "complete_corpus_projection_work_by_scope",
    "mark_corpus_projection_work_failed",
    "mark_corpus_projection_work_failed_by_ids",
    "reconcile_corpus_projection_work",
]
