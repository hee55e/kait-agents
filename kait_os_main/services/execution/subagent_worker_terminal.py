"""Subagent worker terminal settlement (runner-side).

Called by the execution runner after any terminal outcome. If the execution is
a background subagent worker turn, the parent is told through the generic
``tool_background_task`` journal fact (``emit_tool_background_task_terminal_notification``):

    parent still running  -> journal fact wakes the recursion loop
    parent terminal       -> deterministic continuation execution on the parent
                             session (existing scheduler, idempotent per status)

Foreground turns are skipped: the caller already awaited the result inline. A
foreground wait that timed out flips the contract to background first
(``mark_worker_turn_background``), so this path then covers it.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)


async def settle_subagent_worker_terminal(execution_id: str | UUID) -> dict[str, Any]:
    from kait_os_main.core.agents.worker_contract import (
        SubagentWorkerContractError,
        extract_worker_contract_from_input_data,
    )
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models import database as db_runtime
    from kait_os_main.services.execution.pipeline_interrupted_contract import is_terminal_execution_status
    from kait_os_main.services.execution.subagent_worker_service import build_worker_terminal_snapshot
    from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
        emit_tool_background_task_terminal_notification,
    )

    try:
        execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    except (TypeError, ValueError):
        return {"settled": False, "reason": "invalid_execution_id"}

    async with db_runtime.AsyncSessionLocal() as db:
        state = await crud_execution_state.get_execution_state(db, execution_uuid)
        if state is None:
            return {"settled": False, "reason": "execution_not_found"}
        try:
            contract = extract_worker_contract_from_input_data(state.input_data)
        except SubagentWorkerContractError as exc:
            logger.warning("[SubagentWorker] terminal settlement skipped, invalid contract: %s", exc)
            return {"settled": False, "reason": "invalid_contract"}
        if contract is None:
            return {"settled": False, "reason": "not_a_worker"}
        status = str(getattr(state, "status", "") or "")
        if not is_terminal_execution_status(status):
            return {"settled": False, "reason": "not_terminal"}
        # isolation: worktree. Settled on EVERY terminal turn (foreground too):
        # an owned, unchanged checkout is removed; a changed one is preserved
        # and its path/change counts travel with the terminal receipt. The
        # resulting lifecycle state is PERSISTED on this turn's contract (the
        # latest contract is what a resume reads), under the worker locks.
        worktree_receipt = None
        if contract.worktree:
            try:
                worktree_receipt, contract = await settle_and_persist_worker_worktree(
                    db, state=state, contract=contract
                )
            except Exception as exc:  # noqa: BLE001 - never lose the terminal fact over cleanup
                logger.error("[SubagentWorker] worktree settle failed for %s: %s", execution_id, exc, exc_info=True)
                worktree_receipt = {**contract.worktree, "state": "preserved", "reason": f"settle_error:{exc}"}
        promotion = await _promote_lineage_deferrals_best_effort(contract)
        if not contract.background:
            return {"settled": False, "reason": "foreground_turn", "worktree": worktree_receipt, "promotion": promotion}
        snapshot = build_worker_terminal_snapshot(state, contract, worktree=worktree_receipt)

    tool_context = {
        "execution_id": contract.parent_execution_id,
        "tool_call_id": contract.parent_tool_call_id,
        "processor_id": contract.parent_processor_id,
    }
    result = await emit_tool_background_task_terminal_notification(
        task_snapshot=snapshot,
        tool_context=tool_context,
    )
    return {"settled": True, "delivery": result, "promotion": promotion}


async def _promote_lineage_deferrals_best_effort(contract: Any) -> dict[str, Any] | None:
    """A terminal worker turn frees a lineage slot: promote quota-deferred continuations."""
    from kait_os_main.services.execution.subagent_worker_continuation import promote_deferred_worker_continuations

    try:
        return await promote_deferred_worker_continuations(root_session_id=contract.effective_root_session_id)
    except Exception as exc:  # noqa: BLE001 - promotion is retried at the next release; never break settlement
        logger.error("[SubagentWorker] deferred continuation promotion failed: %s", exc, exc_info=True)
        return {"error": str(exc)}


async def settle_and_persist_worker_worktree(db: Any, *, state: Any, contract: Any) -> tuple[dict[str, Any], Any]:
    """Settle the worktree of a terminal turn and persist its lifecycle state.

    Lock order: worker session scope, then (for forked workers) the Parent
    snapshot lifecycle scope; the row is re-read fresh under the locks. A
    successor turn already admitted on the worker session (resume raced the
    terminal) keeps the checkout untouched, so the new turn never starts in a
    directory this cleanup just removed. Returns (receipt, contract-as-persisted).
    """
    from datetime import UTC, datetime

    from sqlalchemy import and_, select
    from sqlalchemy.orm.attributes import flag_modified

    from kait_os_main.core.agents.worker_contract import (
        SUBAGENT_WORKER_PIPELINE_KEY,
        extract_worker_contract_from_input_data,
    )
    from kait_os_main.core.orchestration.graph.execution.context_keys import (
        REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
    )
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES
    from kait_os_main.services.execution.session_continuation_admission import lock_session_continuation_scope
    from kait_os_main.services.execution.subagent_worker_continuation import load_execution_state_fresh_under_lock
    from kait_os_main.services.execution.subagent_worker_worktree import settle_worker_worktree

    user_id = UUID(str(state.user_id))
    ai_instance_id = UUID(str(state.ai_instance_id))
    worker_id = UUID(contract.worker_id)
    execution_id = UUID(str(state.execution_id))
    await lock_session_continuation_scope(db, user_id=user_id, session_id=worker_id, ai_instance_id=ai_instance_id)
    locator = getattr(state, "parent_snapshot_session_id", None)
    if locator not in (None, ""):
        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            lock_parent_session_snapshot_scope,
        )

        await lock_parent_session_snapshot_scope(
            db, user_id=user_id, parent_session_id=UUID(str(locator)), parent_ai_instance_id=ai_instance_id
        )
    fresh = await load_execution_state_fresh_under_lock(db, execution_id)
    if fresh is None:
        return {**contract.worktree, "state": contract.worktree.get("state"), "reason": "execution_missing"}, contract
    fresh_contract = extract_worker_contract_from_input_data(fresh.input_data) or contract
    worktree = fresh_contract.worktree or contract.worktree
    successor = await db.execute(
        select(ExecutionState.execution_id).where(
            and_(
                ExecutionState.session_id == worker_id,
                ExecutionState.execution_id != execution_id,
                ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
            )
        ).limit(1)
    )
    successor_active = successor.first() is not None
    base_receipt = {"path": worktree.get("path"), "branch": worktree.get("branch"), "base_ref": worktree.get("base_ref"), "state": worktree.get("state")}
    owner_worker_id = str(worktree.get("owner_worker_id") or "") or None
    is_owner = not owner_worker_id or owner_worker_id == str(worker_id)
    borrower_active = False
    if is_owner and not successor_active:
        # Nested workers of this lineage may have inherited (borrowed) this
        # checkout: while any of them is active the owner must not remove it.
        borrower_active = await _lineage_uses_checkout(
            db,
            user_id=user_id,
            root_session_id=str(fresh_contract.effective_root_session_id),
            checkout_path=str(worktree.get("path") or ""),
            excluding_execution_id=execution_id,
        )
    if successor_active:
        receipt = {**base_receipt, "reason": "successor_turn_active"}
    elif borrower_active:
        receipt = {**base_receipt, "reason": "borrowed_by_active_nested_worker"}
    elif not is_owner:
        # This worker only BORROWED the checkout (nested inheritance). It never
        # settles someone else's checkout while that owner or another borrower
        # can still use it - but when it is the LAST user, the checkout must not
        # be orphaned either: it is settled on the owner's behalf, under the
        # owner's own session lock, and the outcome is written onto the owner's
        # terminal contract so a later resume sees the truth.
        receipt = {**base_receipt, "reason": "inherited_not_owner"}
        reclaim = await _reclaim_owner_worktree_if_last_user(
            db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            owner_worker_id=UUID(str(owner_worker_id)),
            root_session_id=str(fresh_contract.effective_root_session_id),
            excluding_execution_id=execution_id,
            worktree=worktree,
        )
        if reclaim is not None:
            receipt["owner_reclaim"] = reclaim
    else:
        receipt = await settle_worker_worktree(db, user_id=user_id, worker_id=worker_id, worktree=worktree)
    updated_worktree = {
        **worktree,
        "state": receipt.get("state") or worktree.get("state"),
        "settled_at": datetime.now(UTC).isoformat(),
        "last_receipt": {
            key: receipt.get(key)
            for key in ("state", "reason", "changes", "head", "branch_deleted", "error")
            if receipt.get(key) is not None
        },
    }
    persisted = fresh_contract.with_worktree(updated_worktree)
    updated_input = dict(fresh.input_data or {})
    server_owned = dict(updated_input.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {})
    server_owned[SUBAGENT_WORKER_PIPELINE_KEY] = persisted.to_payload()
    updated_input[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned
    fresh.input_data = updated_input
    flag_modified(fresh, "input_data")
    await db.commit()
    return receipt, persisted


async def _lineage_uses_checkout(
    db: Any,
    *,
    user_id: UUID,
    root_session_id: str,
    checkout_path: str,
    excluding_execution_id: UUID,
) -> bool:
    """Is any OTHER active turn of this lineage bound to ``checkout_path``?"""
    from sqlalchemy import and_, select

    from kait_os_main.core.agents.worker_contract import (
        SUBAGENT_ROOT_SESSION_INPUT_KEY,
        extract_worker_contract_from_input_data,
    )
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES

    rows = (
        await db.execute(
            select(ExecutionState).where(
                and_(
                    ExecutionState.user_id == user_id,
                    ExecutionState.execution_id != excluding_execution_id,
                    ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
                    ExecutionState.input_data[SUBAGENT_ROOT_SESSION_INPUT_KEY].as_string() == root_session_id,
                )
            ).limit(500)
        )
    ).scalars().all()
    wanted = str(checkout_path or "").replace("\\", "/").rstrip("/").lower()
    for row in rows:
        try:
            sibling = extract_worker_contract_from_input_data(getattr(row, "input_data", None))
        except Exception:  # noqa: BLE001 - a malformed sibling is not a lease
            continue
        used = getattr(sibling, "worktree", None) if sibling is not None else None
        if used and str(used.get("path") or "").replace("\\", "/").rstrip("/").lower() == wanted:
            return True
    return False


async def _reclaim_owner_worktree_if_last_user(
    db: Any,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    owner_worker_id: UUID,
    root_session_id: str,
    excluding_execution_id: UUID,
    worktree: Any,
) -> dict[str, Any] | None:
    """Settle an inherited checkout once its owner and every borrower are done.

    Returns the reclaim receipt, or None when the owner is still able to use
    the checkout (nothing is touched then). Bounded and accountable: the git
    lifecycle owner still refuses to remove a changed or foreign checkout, and
    the owner's terminal contract records what happened.
    """
    from datetime import UTC, datetime

    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified

    from kait_os_main.core.agents.worker_contract import (
        SUBAGENT_WORKER_PIPELINE_KEY,
        extract_worker_contract_from_input_data,
    )
    from kait_os_main.core.orchestration.graph.execution.context_keys import (
        REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
    )
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES
    from kait_os_main.services.execution.session_continuation_admission import lock_session_continuation_scope
    from kait_os_main.services.execution.subagent_worker_worktree import settle_worker_worktree

    # Lock order stays root -> child; the owner is a sibling child that has no
    # active turn (checked under its own lock right below), so no cycle exists.
    await lock_session_continuation_scope(db, user_id=user_id, session_id=owner_worker_id, ai_instance_id=ai_instance_id)
    owner_rows = (
        await db.execute(
            select(ExecutionState)
            .where(ExecutionState.session_id == owner_worker_id)
            .order_by(ExecutionState.created_at.asc())
        )
    ).scalars().all()
    if not owner_rows:
        return {"state": "preserved", "reason": "owner_execution_missing"}
    if any(str(getattr(row, "status", "") or "").lower() in ACTIVE_EXECUTION_STATUSES for row in owner_rows):
        return None  # the owner can still use its checkout
    if await _lineage_uses_checkout(
        db,
        user_id=user_id,
        root_session_id=root_session_id,
        checkout_path=str(worktree.get("path") or ""),
        excluding_execution_id=excluding_execution_id,
    ):
        return None  # another borrower is still working in it
    latest = owner_rows[-1]
    try:
        owner_contract = extract_worker_contract_from_input_data(latest.input_data)
    except Exception:  # noqa: BLE001 - an unreadable owner contract is not reclaimable
        return {"state": "preserved", "reason": "owner_contract_invalid"}
    owner_worktree = getattr(owner_contract, "worktree", None) if owner_contract is not None else None
    if not owner_worktree or str(owner_worktree.get("path") or "") != str(worktree.get("path") or ""):
        return {"state": "preserved", "reason": "owner_worktree_mismatch"}
    receipt = await settle_worker_worktree(db, user_id=user_id, worker_id=owner_worker_id, worktree=owner_worktree)
    updated = {
        **owner_worktree,
        "state": receipt.get("state") or owner_worktree.get("state"),
        "settled_at": datetime.now(UTC).isoformat(),
        "reclaimed_by_last_borrower": True,
        "last_receipt": {
            key: receipt.get(key)
            for key in ("state", "reason", "changes", "head", "branch_deleted", "error")
            if receipt.get(key) is not None
        },
    }
    payload = dict(latest.input_data or {})
    server_owned = dict(payload.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {})
    server_owned[SUBAGENT_WORKER_PIPELINE_KEY] = owner_contract.with_worktree(updated).to_payload()
    payload[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned
    latest.input_data = payload
    flag_modified(latest, "input_data")
    await db.commit()
    logger.info(
        "[SubagentWorker] inherited worktree reclaimed by the last borrower: owner=%s state=%s reason=%s",
        owner_worker_id,
        receipt.get("state"),
        receipt.get("reason"),
    )
    return {**receipt, "owner_worker_id": str(owner_worker_id), "persisted": True}


async def settle_subagent_worker_terminal_best_effort(execution_id: str | UUID) -> None:
    try:
        outcome = await settle_subagent_worker_terminal(execution_id)
    except Exception as exc:  # noqa: BLE001 - never let settlement break runner cleanup
        logger.error("[SubagentWorker] terminal settlement failed for %s: %s", execution_id, exc, exc_info=True)
        return
    if outcome.get("settled"):
        logger.info("[SubagentWorker] terminal settled for %s: %s", execution_id, outcome.get("delivery"))


__all__ = [
    "_reclaim_owner_worktree_if_last_user",
    "settle_and_persist_worker_worktree",
    "settle_subagent_worker_terminal",
    "settle_subagent_worker_terminal_best_effort",
]
