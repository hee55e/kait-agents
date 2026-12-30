from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.board import (
    Board,
    BoardAttachment,
    BoardCompactionHandoff,
    BoardFrame,
    BoardMutationReceiptRecord,
    BoardRelation,
    BoardRevision,
)


async def get_board(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
    for_update: bool = False,
) -> Board | None:
    statement = select(Board).where(Board.board_id == board_id, Board.user_id == user_id)
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def get_board_by_idempotency_key(
    db: AsyncSession,
    *,
    user_id: UUID,
    idempotency_key: str,
) -> Board | None:
    result = await db.execute(
        select(Board).where(Board.user_id == user_id, Board.idempotency_key == idempotency_key)
    )
    return result.scalar_one_or_none()


async def compare_and_swap_board_revision(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
    expected_revision: int,
    next_revision: int,
) -> bool:
    """Conditionally advance the Board revision in storage.

    This is the lost-update authority. Row locks remain defense-in-depth, but
    callers must treat a zero-row update as a deterministic revision conflict.
    """
    result = await db.execute(
        update(Board)
        .where(
            Board.user_id == user_id,
            Board.board_id == board_id,
            Board.current_revision == int(expected_revision),
        )
        .values(current_revision=int(next_revision), updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0) == 1


async def get_board_current_revision(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
) -> int | None:
    result = await db.execute(
        select(Board.current_revision).where(Board.user_id == user_id, Board.board_id == board_id)
    )
    value = result.scalar_one_or_none()
    return int(value) if value is not None else None


async def list_boards_bound_to_session(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    for_update: bool = False,
) -> list[Board]:
    statement = select(Board).where(Board.user_id == user_id, Board.session_id == session_id)
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(
        statement.order_by(Board.board_id).execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


async def list_boards_bound_to_ai(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    for_update: bool = False,
) -> list[Board]:
    statement = select(Board).where(Board.user_id == user_id, Board.ai_instance_id == ai_instance_id)
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(
        statement.order_by(Board.board_id).execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


async def list_invalid_scope_bindings(
    db: AsyncSession,
    *,
    user_id: UUID | None = None,
    for_update: bool = False,
) -> list[Board]:
    statement = select(Board).where(
        ((Board.scope == "session") & Board.session_id.is_(None))
        | ((Board.scope == "ai") & Board.ai_instance_id.is_(None))
        | ((Board.scope == "ai") & Board.session_id.is_not(None))
    )
    if user_id is not None:
        statement = statement.where(Board.user_id == user_id)
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(
        statement.order_by(Board.user_id, Board.board_id).execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


async def list_boards(
    db: AsyncSession,
    *,
    user_id: UUID,
    scope: str | None = None,
    session_id: UUID | None = None,
    ai_instance_id: UUID | None = None,
    status: str | None = "active",
    limit: int = 20,
    offset: int = 0,
) -> list[Board]:
    statement = select(Board).where(Board.user_id == user_id)
    if scope:
        statement = statement.where(Board.scope == scope)
    if session_id:
        statement = statement.where(Board.session_id == session_id)
    if ai_instance_id:
        statement = statement.where(Board.ai_instance_id == ai_instance_id)
    if status:
        statement = statement.where(Board.status == status)
    statement = statement.order_by(Board.updated_at.desc(), Board.board_id).offset(offset).limit(limit)
    result = await db.execute(statement)
    return list(result.scalars().all())


async def list_frames(db: AsyncSession, *, board_id: UUID) -> list[BoardFrame]:
    result = await db.execute(
        select(BoardFrame)
        .where(BoardFrame.board_id == board_id)
        .order_by(BoardFrame.order_key.asc().nullslast(), BoardFrame.created_at.asc(), BoardFrame.frame_id)
    )
    return list(result.scalars().all())


async def list_relations(db: AsyncSession, *, board_id: UUID) -> list[BoardRelation]:
    result = await db.execute(
        select(BoardRelation)
        .where(BoardRelation.board_id == board_id)
        .order_by(BoardRelation.created_at.asc(), BoardRelation.relation_id)
    )
    return list(result.scalars().all())


async def list_attachments(db: AsyncSession, *, board_id: UUID) -> list[BoardAttachment]:
    result = await db.execute(
        select(BoardAttachment)
        .where(BoardAttachment.board_id == board_id)
        .order_by(BoardAttachment.created_at.asc(), BoardAttachment.attachment_id)
    )
    return list(result.scalars().all())


async def load_aggregate(
    db: AsyncSession,
    *,
    board_id: UUID,
) -> tuple[list[BoardFrame], list[BoardRelation], list[BoardAttachment]]:
    frames = await list_frames(db, board_id=board_id)
    relations = await list_relations(db, board_id=board_id)
    attachments = await list_attachments(db, board_id=board_id)
    return frames, relations, attachments


async def load_counts(db: AsyncSession, *, board_id: UUID) -> dict[str, int]:
    frame_count = await db.scalar(select(func.count()).select_from(BoardFrame).where(BoardFrame.board_id == board_id))
    relation_count = await db.scalar(
        select(func.count()).select_from(BoardRelation).where(BoardRelation.board_id == board_id)
    )
    attachment_count = await db.scalar(
        select(func.count()).select_from(BoardAttachment).where(BoardAttachment.board_id == board_id)
    )
    return {
        "frame_count": int(frame_count or 0),
        "relation_count": int(relation_count or 0),
        "attachment_count": int(attachment_count or 0),
    }


async def get_compaction_handoff(
    db: AsyncSession,
    *,
    board_id: UUID,
    snapshot_id: str,
    descriptor_digest: str,
) -> BoardCompactionHandoff | None:
    result = await db.execute(
        select(BoardCompactionHandoff).where(
            BoardCompactionHandoff.board_id == board_id,
            BoardCompactionHandoff.snapshot_id == snapshot_id,
            BoardCompactionHandoff.descriptor_digest == descriptor_digest,
        )
    )
    return result.scalar_one_or_none()


async def add_compaction_handoff(
    db: AsyncSession,
    *,
    board_id: UUID,
    user_id: UUID,
    session_id: UUID,
    snapshot_id: str,
    basis_revision: int,
    detail: str,
    selected_frame_ids: list[str],
    selection_digest: str,
    projection_digest: str,
    descriptor_digest: str,
) -> BoardCompactionHandoff:
    row = BoardCompactionHandoff(
        board_id=board_id,
        user_id=user_id,
        session_id=session_id,
        snapshot_id=snapshot_id,
        basis_revision=basis_revision,
        detail=detail,
        selected_frame_ids=selected_frame_ids,
        selection_digest=selection_digest,
        projection_digest=projection_digest,
        descriptor_digest=descriptor_digest,
    )
    db.add(row)
    await db.flush()
    return row


async def list_compaction_handoffs(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
    snapshot_id: str | None = None,
    limit: int = 100,
) -> list[BoardCompactionHandoff]:
    statement = select(BoardCompactionHandoff).where(
        BoardCompactionHandoff.user_id == user_id,
        BoardCompactionHandoff.board_id == board_id,
    )
    if snapshot_id:
        statement = statement.where(BoardCompactionHandoff.snapshot_id == snapshot_id)
    result = await db.execute(
        statement.order_by(BoardCompactionHandoff.created_at.desc(), BoardCompactionHandoff.handoff_id).limit(limit)
    )
    return list(result.scalars().all())


async def get_mutation_receipt(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
    action: str,
    idempotency_key: str,
) -> BoardMutationReceiptRecord | None:
    result = await db.execute(
        select(BoardMutationReceiptRecord).where(
            BoardMutationReceiptRecord.user_id == user_id,
            BoardMutationReceiptRecord.board_id == board_id,
            BoardMutationReceiptRecord.action == action,
            BoardMutationReceiptRecord.idempotency_key == idempotency_key,
        )
    )
    return result.scalar_one_or_none()


async def add_mutation_receipt(
    db: AsyncSession,
    *,
    user_id: UUID,
    board_id: UUID,
    action: str,
    idempotency_key: str,
    request_fingerprint: str,
    receipt: dict[str, Any],
) -> BoardMutationReceiptRecord:
    row = BoardMutationReceiptRecord(
        user_id=user_id,
        board_id=board_id,
        action=action,
        idempotency_key=idempotency_key,
        request_fingerprint=request_fingerprint,
        receipt=receipt,
    )
    db.add(row)
    await db.flush()
    return row


async def count_explicit_checkpoints(
    db: AsyncSession,
    *,
    board_id: UUID,
) -> int:
    value = await db.scalar(
        select(func.count())
        .select_from(BoardRevision)
        .where(
            BoardRevision.board_id == board_id,
            BoardRevision.revision_kind == "checkpoint",
        )
    )
    return int(value or 0)


async def get_revision(
    db: AsyncSession,
    *,
    board_id: UUID,
    revision_number: int,
) -> BoardRevision | None:
    result = await db.execute(
        select(BoardRevision).where(
            BoardRevision.board_id == board_id,
            BoardRevision.revision_number == revision_number,
        )
    )
    return result.scalar_one_or_none()


async def list_revisions(
    db: AsyncSession,
    *,
    board_id: UUID,
    limit: int = 50,
) -> list[BoardRevision]:
    result = await db.execute(
        select(BoardRevision)
        .where(BoardRevision.board_id == board_id)
        .order_by(BoardRevision.revision_number.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_frames_by_ids(
    db: AsyncSession,
    *,
    board_id: UUID,
    frame_ids: Sequence[UUID],
) -> list[BoardFrame]:
    if not frame_ids:
        return []
    result = await db.execute(
        select(BoardFrame).where(BoardFrame.board_id == board_id, BoardFrame.frame_id.in_(list(frame_ids)))
    )
    return list(result.scalars().all())


async def delete_relation_for_frame(db: AsyncSession, *, board_id: UUID, frame_id: UUID) -> None:
    result = await db.execute(
        select(BoardRelation).where(
            BoardRelation.board_id == board_id,
            (BoardRelation.source_frame_id == frame_id) | (BoardRelation.target_frame_id == frame_id),
        )
    )
    for relation in result.scalars().all():
        await db.delete(relation)


async def delete_attachments_for_frame(db: AsyncSession, *, board_id: UUID, frame_id: UUID) -> None:
    result = await db.execute(
        select(BoardAttachment).where(
            BoardAttachment.board_id == board_id,
            BoardAttachment.frame_id == frame_id,
        )
    )
    for attachment in result.scalars().all():
        await db.delete(attachment)


__all__ = [
    "add_compaction_handoff",
    "count_explicit_checkpoints",
    "compare_and_swap_board_revision",
    "delete_attachments_for_frame",
    "delete_relation_for_frame",
    "add_mutation_receipt",
    "get_board",
    "get_board_by_idempotency_key",

    "get_board_current_revision",
    "get_compaction_handoff",
    "get_mutation_receipt",
    "get_frames_by_ids",
    "get_revision",
    "list_attachments",
    "list_boards_bound_to_ai",
    "list_boards_bound_to_session",
    "list_compaction_handoffs",
    "list_invalid_scope_bindings",
    "list_boards",
    "list_frames",
    "list_relations",
    "list_revisions",
    "load_aggregate",
    "load_counts",
]
