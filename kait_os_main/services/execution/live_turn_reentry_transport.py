"""Durable re-entry catch-up for admitted execution event subscriptions."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Mapping
from uuid import UUID

from kait_os_main.core.common.events import EventType, InternalEventType, extract_event_payload
from kait_os_main.db_models.execution_state import ExecutionState
from sqlalchemy.ext.asyncio import AsyncSession
from kait_os_main.services.events.event_types import is_terminal_event
from kait_os_main.services.execution import execution_liveness_reconciliation
from kait_os_main.services.execution.live_turn_reentry_read_model import (
    LiveTurnReentryJournalDelta,
    LiveTurnReentrySnapshot,
    get_live_turn_reentry_journal_tail_seq,
    list_live_turn_reentry_journal_page,
    load_live_turn_reentry_snapshot,
)

_INTERNAL_CONTROL_EVENT_TYPES: frozenset[str] = frozenset(
    {InternalEventType.INPUT_INJECTION_REQUEST.value}
)
_PAGE_SIZE = 500
_StateLoader = Callable[[AsyncSession, UUID, UUID], Awaitable[ExecutionState | None]]


async def _list_live_turn_reentry_catchup(
    *,
    execution_id: UUID,
    after_seq: int,
    target_seq: int,
) -> tuple[list[LiveTurnReentryJournalDelta], int, dict[str, object] | None]:
    """Load the contiguous journal prefix through one captured target sequence."""
    from kait_os_main.db_models.database import AsyncSessionLocal

    cursor = max(0, int(after_seq))
    target = max(0, int(target_seq))
    deltas: list[LiveTurnReentryJournalDelta] = []
    while cursor < target:
        async with AsyncSessionLocal() as catchup_db:
            page = await list_live_turn_reentry_journal_page(
                catchup_db,
                execution_id=str(execution_id),
                after_seq=cursor,
                limit=_PAGE_SIZE,
            )
        if not page:
            break
        expected_seq = cursor + 1
        advanced = False
        for delta in page:
            if delta.seq <= cursor:
                continue
            if delta.seq != expected_seq:
                return deltas, cursor, {
                    "execution_id": str(execution_id),
                    "reason": "cursor_unavailable",
                    "journal_watermark": cursor,
                    "expected_seq": expected_seq,
                    "observed_seq": delta.seq,
                }
            deltas.append(delta)
            cursor = delta.seq
            expected_seq = cursor + 1
            advanced = True
            if cursor >= target:
                break
        if not advanced or len(page) < _PAGE_SIZE:
            break
    if cursor < target:
        return deltas, cursor, {
            "execution_id": str(execution_id),
            "reason": "cursor_unavailable",
            "journal_watermark": cursor,
            "expected_seq": cursor + 1,
            "observed_seq": target,
        }
    return deltas, cursor, None


async def load_live_turn_reentry_after_subscription(
    *,
    execution_id: UUID,
    user_id: UUID,
    state_loader: _StateLoader | None = None,
) -> tuple[ExecutionState | None, LiveTurnReentrySnapshot | None]:
    """Re-read ownership state and fold its durable snapshot after admission."""
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as stream_db:
        if state_loader is None:
            state, reconciled = await execution_liveness_reconciliation.reconcile_execution_liveness(
                stream_db,
                execution_id,
                user_id=user_id,
            )
            if reconciled:
                await stream_db.commit()
        else:
            state = await state_loader(stream_db, execution_id, user_id)
        snapshot = (
            await load_live_turn_reentry_snapshot(stream_db, state=state)
            if state is not None
            else None
        )
    return state, snapshot


def _require_terminal_durable_snapshot_coverage(
    *,
    execution_id: UUID,
    snapshot: LiveTurnReentrySnapshot | None,
    target_seq: int,
    recovery_stage: str,
) -> None:
    """Reject recovery that cannot prove the captured terminal journal fence."""
    if snapshot is None:
        raise RuntimeError(
            f"terminal durable {recovery_stage} snapshot unavailable: "
            f"execution_id={execution_id}"
        )

    watermark = int(snapshot.journal_watermark or 0)
    gap = getattr(snapshot, "gap", None)
    if gap is not None or watermark < target_seq:
        raise RuntimeError(
            f"terminal durable {recovery_stage} snapshot did not reach the captured journal tail: "
            f"execution_id={execution_id} target_seq={target_seq} "
            f"watermark={watermark} gap={gap}"
        )


async def iter_terminal_durable_reentry_catchup(
    *,
    execution_id: UUID,
    user_id: UUID,
    reentry_snapshot: LiveTurnReentrySnapshot | None,
    state_loader: _StateLoader | None = None,
) -> AsyncIterator[dict[str, object]]:
    """Drain committed journal truth before a terminal transport event closes."""
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as tail_db:
        terminal_target_seq = await get_live_turn_reentry_journal_tail_seq(
            tail_db,
            execution_id=str(execution_id),
        )

    if reentry_snapshot is None:
        _state, fresh_snapshot = await load_live_turn_reentry_after_subscription(
            execution_id=execution_id,
            user_id=user_id,
            state_loader=state_loader,
        )
        _require_terminal_durable_snapshot_coverage(
            execution_id=execution_id,
            snapshot=fresh_snapshot,
            target_seq=terminal_target_seq,
            recovery_stage="bootstrap",
        )
        assert fresh_snapshot is not None
        yield {
            "event": "execution_reentry_snapshot",
            "data": fresh_snapshot.to_dict(),
            "event_id": f"{execution_id}:{fresh_snapshot.journal_watermark}",
        }
        return

    catchup_rows, recovered_cursor, reset_payload = await _list_live_turn_reentry_catchup(
        execution_id=execution_id,
        after_seq=reentry_snapshot.journal_watermark,
        target_seq=terminal_target_seq,
    )
    for delta in catchup_rows:
        yield {
            "event": "execution_reentry_journal_delta",
            "data": delta.to_dict(),
            "event_id": f"{execution_id}:{delta.seq}",
        }
    reentry_snapshot.journal_watermark = int(recovered_cursor)
    if reset_payload is None:
        return

    yield {
        "event": "execution_reentry_reset_required",
        "data": reset_payload,
    }
    _state, fresh_snapshot = await load_live_turn_reentry_after_subscription(
        execution_id=execution_id,
        user_id=user_id,
        state_loader=state_loader,
    )
    _require_terminal_durable_snapshot_coverage(
        execution_id=execution_id,
        snapshot=fresh_snapshot,
        target_seq=terminal_target_seq,
        recovery_stage="reset",
    )
    assert fresh_snapshot is not None
    yield {
        "event": "execution_reentry_snapshot",
        "data": fresh_snapshot.to_dict(),
        "event_id": f"{execution_id}:{fresh_snapshot.journal_watermark}",
    }


async def iter_live_turn_reentry_subscription_events(
    *,
    execution_id: UUID,
    user_id: UUID,
    subscription: AsyncIterable[Mapping[str, object]],
    reentry_snapshot: LiveTurnReentrySnapshot | None,
    state_loader: _StateLoader | None = None,
) -> AsyncIterator[dict[str, object]]:
    """Project one admitted subscription through the durable catch-up protocol."""
    async for event in subscription:
        event_type = str(event.get("event") or "unknown")
        if event_type in _INTERNAL_CONTROL_EVENT_TYPES:
            continue
        event_data = extract_event_payload(dict(event))

        if event_type == EventType.EXECUTION_JOURNAL_APPEND.value:
            journal_seq = event_data.get("seq") if isinstance(event_data, Mapping) else None
            if (
                reentry_snapshot is not None
                and isinstance(journal_seq, int)
                and journal_seq <= reentry_snapshot.journal_watermark
            ):
                continue
            if (
                reentry_snapshot is not None
                and isinstance(journal_seq, int)
                and journal_seq > reentry_snapshot.journal_watermark
            ):
                catchup_rows, recovered_cursor, reset_payload = (
                    await _list_live_turn_reentry_catchup(
                        execution_id=execution_id,
                        after_seq=reentry_snapshot.journal_watermark,
                        target_seq=journal_seq,
                    )
                )
                for delta in catchup_rows:
                    yield {
                        "event": "execution_reentry_journal_delta",
                        "data": delta.to_dict(),
                        "event_id": f"{execution_id}:{delta.seq}",
                    }
                reentry_snapshot.journal_watermark = int(recovered_cursor)
                if reset_payload is not None:
                    yield {
                        "event": "execution_reentry_reset_required",
                        "data": reset_payload,
                    }
                    _reset_state, fresh_snapshot = (
                        await load_live_turn_reentry_after_subscription(
                            execution_id=execution_id,
                            user_id=user_id,
                            state_loader=state_loader,
                        )
                    )
                    if fresh_snapshot is not None:
                        reentry_snapshot = fresh_snapshot
                        yield {
                            "event": "execution_reentry_snapshot",
                            "data": fresh_snapshot.to_dict(),
                            "event_id": f"{execution_id}:{fresh_snapshot.journal_watermark}",
                        }
                continue

        if is_terminal_event(event_type):
            async for durable_event in iter_terminal_durable_reentry_catchup(
                execution_id=execution_id,
                user_id=user_id,
                reentry_snapshot=reentry_snapshot,
                state_loader=state_loader,
            ):
                yield durable_event
            yield {"event": event_type, "data": event_data}
            break

        yield {"event": event_type, "data": event_data}


__all__ = [
    "iter_live_turn_reentry_subscription_events",
    "iter_terminal_durable_reentry_catchup",
    "load_live_turn_reentry_after_subscription",
]
