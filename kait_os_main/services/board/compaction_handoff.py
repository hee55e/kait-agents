from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import Any, Iterable
from uuid import UUID

from kait_os_main.schemas.board import BoardProjectionDescriptor

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BoardCompactionHandoffBatchResult:
    attempted: int = 0
    recorded: int = 0
    failed: int = 0


async def _rollback_best_effort(db_session: Any) -> None:
    rollback = getattr(db_session, "rollback", None)
    if not callable(rollback):
        return
    try:
        rollback_result = rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result
    except Exception as exc:
        logger.warning(
            "[BoardCompactionHandoff] Failed to rollback isolated handoff error: %s",
            exc,
        )


async def record_board_compaction_handoffs_best_effort(
    *,
    db_session: Any,
    user_id: UUID,
    session_id: UUID,
    snapshot_id: str,
    descriptors: Iterable[BoardProjectionDescriptor | dict[str, Any]] | None,
) -> BoardCompactionHandoffBatchResult:
    """Record Board-owned snapshot associations without changing compaction success.

    The compaction summary is already committed before this helper is called. Each
    descriptor is committed independently so one failed Board association cannot
    roll back either the summary or a previously recorded association.
    """

    candidates = list(descriptors or [])
    if not candidates:
        return BoardCompactionHandoffBatchResult()

    from kait_os_main.services.board.service import BoardService

    board_service = BoardService()
    recorded = 0
    failed = 0
    for descriptor in candidates:
        try:
            await board_service.record_compaction_handoff(
                db_session,
                user_id=user_id,
                session_id=session_id,
                snapshot_id=snapshot_id,
                descriptor=descriptor,
                commit=True,
            )
            recorded += 1
        except Exception as exc:
            failed += 1
            await _rollback_best_effort(db_session)
            digest = ""
            if isinstance(descriptor, BoardProjectionDescriptor):
                digest = descriptor.descriptor_digest
            elif isinstance(descriptor, dict):
                digest = str(descriptor.get("descriptor_digest") or "")
            logger.warning(
                "[BoardCompactionHandoff] Best-effort handoff failed "
                "(session=%s snapshot=%s descriptor=%s): %s",
                session_id,
                snapshot_id,
                digest[:12] or "unknown",
                exc,
            )

    return BoardCompactionHandoffBatchResult(
        attempted=len(candidates),
        recorded=recorded,
        failed=failed,
    )


__all__ = [
    "BoardCompactionHandoffBatchResult",
    "record_board_compaction_handoffs_best_effort",
]
