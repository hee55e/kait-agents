"""PostgreSQL transaction locking for authoritative Corpus mutations.

All durable imprint and hierarchy-edge writers share the processor-partition lock.
Commands that also mutate existing imprints then acquire sorted imprint scopes.  The
only supported PostgreSQL isolation is READ COMMITTED; transaction-scoped advisory
locks must remain visible across a following statement so AUTOCOMMIT fails closed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def corpus_partition_mutation_lock_key(*, user_id: UUID, processor_id: UUID) -> str:
    return f"corpus_partition_mutation:{user_id}:{processor_id}"


def corpus_imprint_mutation_lock_key(
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
) -> str:
    return f"corpus_imprint_mutation:{user_id}:{processor_id}:{imprint_id}"


def _dialect_name(db: Any) -> str:
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()


async def _acquire_postgresql_transaction_lock(
    db: AsyncSession,
    *,
    lock_key: str,
    contract_name: str,
) -> bool:
    if _dialect_name(db) not in {"postgresql", "postgres"}:
        return False

    isolation_result = await db.execute(text("SHOW transaction_isolation"))
    isolation_level = str(isolation_result.scalar_one() or "").strip().lower().replace("_", " ")
    if isolation_level != "read committed":
        raise RuntimeError(
            f"{contract_name} requires PostgreSQL READ COMMITTED isolation; "
            f"effective isolation is {isolation_level or 'unknown'}"
        )

    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )
    held_result = await db.execute(
        text(
            "SELECT EXISTS("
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
            f"{contract_name} advisory lock did not persist across statements; "
            "PostgreSQL AUTOCOMMIT or an equivalent unsafe transaction mode is unsupported"
        )
    return True


async def lock_corpus_partition_mutation_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
) -> bool:
    """Serialize every authoritative mutation in one user+processor partition."""

    return await _acquire_postgresql_transaction_lock(
        db,
        lock_key=corpus_partition_mutation_lock_key(
            user_id=user_id,
            processor_id=processor_id,
        ),
        contract_name="Corpus partition mutation",
    )


async def lock_corpus_imprint_mutation_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    partition_locked: bool = False,
) -> bool:
    """Acquire the partition scope first, then one imprint scope."""

    partition_result = False
    if not partition_locked:
        partition_result = await lock_corpus_partition_mutation_scope(
            db,
            user_id=user_id,
            processor_id=processor_id,
        )
    imprint_result = await _acquire_postgresql_transaction_lock(
        db,
        lock_key=corpus_imprint_mutation_lock_key(
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        ),
        contract_name="Corpus imprint mutation",
    )
    return partition_result or imprint_result


async def lock_corpus_mutation_scopes(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: Iterable[UUID] = (),
) -> bool:
    """Acquire ``partition -> sorted unique imprint IDs`` in canonical order."""

    locked = await lock_corpus_partition_mutation_scope(
        db,
        user_id=user_id,
        processor_id=processor_id,
    )
    for imprint_id in sorted(set(imprint_ids), key=str):
        locked = (
            await lock_corpus_imprint_mutation_scope(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
                partition_locked=True,
            )
            or locked
        )
    return locked


__all__ = [
    "corpus_imprint_mutation_lock_key",
    "corpus_partition_mutation_lock_key",
    "lock_corpus_imprint_mutation_scope",
    "lock_corpus_mutation_scopes",
    "lock_corpus_partition_mutation_scope",
]
