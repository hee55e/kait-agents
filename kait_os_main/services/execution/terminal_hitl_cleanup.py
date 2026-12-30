"""Post-commit owner for terminal execution HITL capability cleanup.

ExecutionState persistence owns terminal truth while the HITL registry owns the
short-lived approval capability. Terminal writers queue execution ids in the
SQLAlchemy Session transaction; only a successful commit may consume those
capabilities. Rollback discards the queue and preserves pending approvals.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from kait_os_main.core.execution.hitl_registry import get_hitl_registry
from kait_os_main.services.execution.pipeline_interrupted_contract import TERMINAL_EXECUTION_STATUSES

logger = logging.getLogger(__name__)

_PENDING_TERMINAL_HITL_CLEANUP_KEY = "_pending_terminal_hitl_cleanup_execution_ids"


def _session_info_for_db(db: Any) -> dict[str, Any] | None:
    sync_session = getattr(db, "sync_session", None)
    info = getattr(sync_session, "info", None) if sync_session is not None else getattr(db, "info", None)
    return info if isinstance(info, dict) else None


def _normalize_execution_ids(execution_ids: Any) -> set[str]:
    if execution_ids is None:
        return set()
    if isinstance(execution_ids, (str, bytes)):
        candidates: Iterable[Any] = (execution_ids,)
    else:
        try:
            candidates = iter(execution_ids)
        except TypeError:
            candidates = (execution_ids,)
    return {
        str(execution_id or "").strip()
        for execution_id in candidates
        if str(execution_id or "").strip()
    }


def is_terminal_hitl_cleanup_required(
    *,
    status: Any,
    error_info: dict[str, Any] | None = None,
) -> bool:
    """Return whether this state ended execution ownership of its HITL capability.

    ``interrupted`` with HITL provenance is a resumable pause, not terminal
    ownership loss. Every other persisted terminal status must consume pending
    approval capabilities after commit.
    """

    normalized_status = str(status or "").strip().lower()
    if normalized_status not in TERMINAL_EXECUTION_STATUSES:
        return False
    if normalized_status != "interrupted":
        return True
    payload = error_info if isinstance(error_info, dict) else {}
    reason = str(payload.get("reason") or "").strip().lower()
    reason_category = str(payload.get("reason_category") or "").strip().lower()
    return reason != "hitl" and reason_category != "hitl"


def queue_terminal_hitl_cleanup_for_state(db: Any, state: Any) -> int:
    """Queue one state when it represents actual terminal ownership loss."""

    if state is None or not is_terminal_hitl_cleanup_required(
        status=getattr(state, "status", None),
        error_info=getattr(state, "error_info", None),
    ):
        return 0
    return queue_terminal_hitl_cleanup(db, [getattr(state, "execution_id", None)])


def queue_terminal_hitl_cleanup(db: Any, execution_ids: Any) -> int:
    """Queue terminal execution ids for cleanup only after this transaction commits."""

    normalized_ids = _normalize_execution_ids(execution_ids)
    if not normalized_ids:
        return 0
    session_info = _session_info_for_db(db)
    if session_info is None:
        logger.warning(
            "[TerminalHITLCleanup] Cannot queue terminal cleanup without SQLAlchemy Session.info: executions=%s",
            sorted(normalized_ids),
        )
        return 0
    pending = session_info.setdefault(_PENDING_TERMINAL_HITL_CLEANUP_KEY, set())
    if not isinstance(pending, set):
        pending = set(_normalize_execution_ids(pending))
        session_info[_PENDING_TERMINAL_HITL_CLEANUP_KEY] = pending
    before = len(pending)
    pending.update(normalized_ids)
    return len(pending) - before


@event.listens_for(Session, "after_commit")
def _clear_terminal_hitl_after_commit(session: Session) -> None:
    pending = session.info.pop(_PENDING_TERMINAL_HITL_CLEANUP_KEY, None)
    execution_ids = _normalize_execution_ids(pending)
    if not execution_ids:
        return
    try:
        cleared = get_hitl_registry().clear_pending_for_executions(execution_ids)
        logger.info(
            "[TerminalHITLCleanup] Post-commit cleanup processed: executions=%d cleared=%d",
            len(execution_ids),
            cleared,
        )
    except Exception:
        # The DB terminal commit is already authoritative and cannot be rolled
        # back here. Keep this best-effort boundary visible for reconciliation.
        logger.warning(
            "[TerminalHITLCleanup] Post-commit registry cleanup failed: executions=%s",
            sorted(execution_ids),
            exc_info=True,
        )


@event.listens_for(Session, "after_rollback")
def _discard_terminal_hitl_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_TERMINAL_HITL_CLEANUP_KEY, None)


__all__ = [
    "is_terminal_hitl_cleanup_required",
    "queue_terminal_hitl_cleanup",
    "queue_terminal_hitl_cleanup_for_state",
]
