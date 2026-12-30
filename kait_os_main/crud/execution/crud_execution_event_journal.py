from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState


def _scope_to_personal_session_binding(
    stmt: Select,
    *,
    session_id: UUID | str,
) -> Select:
    state_owner_matches = and_(
        ExecutionState.user_id == ChatSession.user_id,
        ExecutionState.ai_instance_id == ChatSession.ai_instance_id,
        ExecutionState.session_id == ChatSession.session_id,
    )
    return (
        stmt.join(
            ChatSession,
            ChatSession.session_id == ExecutionEventJournal.session_id,
        )
        .join(
            ExecutionState,
            ExecutionState.execution_id == ExecutionEventJournal.execution_id,
        )
        .where(
            ExecutionEventJournal.session_id == session_id,
            ExecutionEventJournal.user_id == ChatSession.user_id,
            ExecutionEventJournal.ai_instance_id == ChatSession.ai_instance_id,
            state_owner_matches,
        )
    )


async def get_next_execution_event_seq(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
) -> int:
    stmt: Select = select(func.max(ExecutionEventJournal.seq)).where(ExecutionEventJournal.execution_id == execution_id)
    result = await db.execute(stmt)
    current_max = result.scalar_one_or_none()
    return int(current_max or 0) + 1


async def get_execution_event_max_seq(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
) -> int:
    """Return the current committed execution-scoped journal tail."""
    stmt: Select = select(func.max(ExecutionEventJournal.seq)).where(
        ExecutionEventJournal.execution_id == execution_id
    )
    result = await db.execute(stmt)
    current_max = result.scalar_one_or_none()
    return int(current_max or 0)


async def get_execution_event_by_idempotency_key(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    idempotency_key: str,
) -> ExecutionEventJournal | None:
    stmt: Select = (
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == execution_id,
            ExecutionEventJournal.idempotency_key == idempotency_key,
        )
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def append_execution_event(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    session_id: UUID | str | None,
    ai_instance_id: UUID | str | None,
    user_id: UUID | str | None,
    turn_id: str | None,
    stream_id: str | None,
    seq: int,
    event_type: str,
    source: str,
    payload: dict[str, Any],
    idempotency_key: str | None,
    created_at: datetime,
) -> ExecutionEventJournal:
    row = ExecutionEventJournal(
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        stream_id=stream_id,
        seq=seq,
        event_type=event_type,
        source=source,
        payload=payload,
        idempotency_key=idempotency_key,
        created_at=created_at,
    )
    db.add(row)
    await db.flush()
    return row


async def list_execution_events(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    after_seq: int | None = None,
    limit: int = 1000,
    tail_window: bool = False,
    personal_session_id: UUID | str | None = None,
) -> list[ExecutionEventJournal]:
    stmt: Select = select(ExecutionEventJournal).where(ExecutionEventJournal.execution_id == execution_id)
    if personal_session_id is not None:
        stmt = _scope_to_personal_session_binding(
            stmt,
            session_id=personal_session_id,
        )
    if after_seq is not None:
        stmt = stmt.where(ExecutionEventJournal.seq > after_seq)

    normalized_limit = max(limit, 1)
    if tail_window:
        stmt = stmt.order_by(ExecutionEventJournal.seq.desc(), ExecutionEventJournal.created_at.desc()).limit(
            normalized_limit
        )
        result = await db.execute(stmt)
        rows = list(result.scalars().all())
        rows.reverse()
        return rows

    stmt = stmt.order_by(ExecutionEventJournal.seq.asc(), ExecutionEventJournal.created_at.asc()).limit(
        normalized_limit
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def count_execution_events(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    personal_session_id: UUID | str | None = None,
) -> int:
    """Count journal rows with the same admissibility as the bounded tail read.

    Lets a truncated window be refused without loading its payload rows.
    """
    stmt: Select = select(func.count()).select_from(ExecutionEventJournal).where(
        ExecutionEventJournal.execution_id == execution_id
    )
    if personal_session_id is not None:
        stmt = _scope_to_personal_session_binding(
            stmt,
            session_id=personal_session_id,
        )
    result = await db.execute(stmt)
    return int(result.scalar() or 0)


async def list_recent_execution_ids_for_session(
    db: AsyncSession,
    *,
    session_id: UUID | str,
    limit: int = 10,
    require_personal_binding: bool = False,
) -> list[UUID | str]:
    last_created_at = func.max(ExecutionEventJournal.created_at).label("last_created_at")
    stmt: Select = select(ExecutionEventJournal.execution_id, last_created_at).where(
        ExecutionEventJournal.session_id == session_id
    )
    if require_personal_binding:
        stmt = _scope_to_personal_session_binding(
            stmt,
            session_id=session_id,
        )
    stmt = (
        stmt.group_by(ExecutionEventJournal.execution_id)
        .order_by(last_created_at.desc())
        .limit(max(limit, 1))
    )
    result = await db.execute(stmt)
    return [row[0] for row in result.all()]
