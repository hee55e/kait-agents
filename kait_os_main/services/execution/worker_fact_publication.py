"""Direct owner of delegated worker-fact publication and parent delivery.

Terminalization and restart reconciliation call this lifecycle directly. Journal,
cohort and continuation authorities retain their existing transaction policies.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal, TypedDict, cast
from uuid import UUID

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import select
from sqlalchemy.exc import NoInspectionAvailable
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.processor_termination import ProcessorTerminationClass, build_processor_termination_payload
from kait_os_main.core.execution.delegation_events import (
    JOURNAL_EVENT_TYPE_WORKER_FACT, RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT,
    extract_delegation_parent_linkage, extract_result_delivery_metadata,
    should_await_parent_notification, should_track_in_parent_session,
)
from kait_os_main.core.execution.delegation_obligation import apply_delegation_parent_completion_report_delivery_marker
from kait_os_main.core.execution.delegation_observability import build_delegate_execution_obs_context, emit_delegate_obs
from kait_os_main.services.execution import result_diagnostics, worker_fact_result_projection
from kait_os_main.services.execution.worker_fact_result_projection import WorkerResultState
from kait_os_main.services.execution.execution_input_metadata import extract_execution_turn_id
from kait_os_main.services.execution.delegation_evidence_cohort import (
    extract_evidence_cohort_binding, record_terminal_evidence_and_claim_synthesis,
    schedule_claimed_evidence_cohort_synthesis, schedule_manual_collection_batch_ready_continuation,
)
from kait_os_main.services.execution.journal_writer import append_execution_event_isolated, wait_for_pending_execution_journal_signal_flushes
from kait_os_main.services.execution.liveness_policy import explicit_stop_actor, is_delegation_caller_cancel
from kait_os_main.services.execution.pipeline_interrupted_contract import is_terminal_execution_status
from kait_os_main.utils.logger import mask_identifier
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger("kait_os_main.services.execution.execution_runner")
EnqueueExecution = Callable[[str], Awaitable[None]]


class WorkerFactPublicationReceipt(TypedDict):
    worker_fact_reconciled: bool
    fact_state: Literal["existing", "appended"]
    notification_state: object
    notification: dict[str, object] | None
    retryable: bool


async def _mark_worker_completion_report_published(
    *,
    db: AsyncSession,
    worker_state: object,
    parent_scope_locked_session_id: object,
) -> None:
    """Persist that worker_fact delivery has a parent-side continuation surface.

    The marker is separate from result_seen_at. It prevents the same completed
    worker result from being projected again through unchecked worker prompt-tail
    context while still preserving the child execution as the durable ticket.
    """

    try:
        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            mutate_execution_input_data_for_user,
        )

        changed = await mutate_execution_input_data_for_user(
            db,
            execution_id=UUID(str(getattr(worker_state, "execution_id", ""))),
            user_id=UUID(str(getattr(worker_state, "user_id", ""))),
            mutate=apply_delegation_parent_completion_report_delivery_marker,
            parent_scope_locked_session_id=parent_scope_locked_session_id,
        )
        if changed is not True:
            return None
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
    except Exception as exc:
        # Delivery already happened; do not fail the parent wake path because a
        # projection de-dup marker could not be written. The result remains
        # recoverable through worker_fact/fetch.
        logger.warning(
            "[ExecutionRunner] Failed to mark delegated worker completion report as published: %s",
            exc,
        )


async def _load_worker_identity(*, db: AsyncSession, ai_instance_id: object) -> dict[str, str] | None:
    from sqlalchemy import select

    from kait_os_main.db_models.cognitive_architecture import AIInstance

    if ai_instance_id in (None, ""):
        return None

    try:
        result = await db.execute(select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id))
    except Exception:
        # Indistinguishable from a missing instance to callers, so make the DB
        # failure visible here; the wake path continues without worker identity.
        logger.warning(
            "[ExecutionRunner] Worker identity lookup failed for ai_instance=%s; "
            "continuing without delegate actor metadata",
            mask_identifier(ai_instance_id),
            exc_info=True,
        )
        return None

    ai_instance = result.scalar_one_or_none()
    if ai_instance is None:
        return None

    actor: dict[str, str] = {
        "kind": "resident_ai",
        "origin": "delegate_callback",
        "id": str(getattr(ai_instance, "ai_instance_id", ai_instance_id)),
    }
    name = coerce_optional_text(getattr(ai_instance, "name", None))
    category = coerce_optional_text(getattr(ai_instance, "category", None))
    profile_image_url = coerce_optional_text(getattr(ai_instance, "profile_image_url", None))
    if name:
        actor["name"] = name
    if category:
        actor["category"] = category
    if profile_image_url:
        actor["profile_image_url"] = profile_image_url
    return actor


async def _reload_parent_after_worker_fact_commit(
    *,
    db: AsyncSession,
    parent_state: object,
) -> object | None:
    """Serialize with parent completion and reload its authoritative terminality.

    The worker fact is committed through an isolated journal transaction. The
    caller's parent ORM object may therefore predate a concurrent parent terminal
    commit. Acquire the shared session-continuation scope mutex, then force a
    fresh row projection before choosing the live-parent or terminal-continuation
    delivery owner.
    """

    from sqlalchemy.ext.asyncio import AsyncSession

    if not isinstance(db, AsyncSession):
        return parent_state

    parent_execution_id = getattr(parent_state, "execution_id", None)
    user_id = getattr(parent_state, "user_id", None)
    session_id = getattr(parent_state, "session_id", None)
    ai_instance_id = getattr(parent_state, "ai_instance_id", None)
    try:
        parent_execution_uuid = UUID(str(parent_execution_id))
        user_uuid = UUID(str(user_id))
        session_uuid = UUID(str(session_id))
        ai_instance_uuid = UUID(str(ai_instance_id))
    except (TypeError, ValueError):
        return None

    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.session_continuation_admission import (
        lock_session_continuation_scope,
    )

    await lock_session_continuation_scope(
        db,
        user_id=user_uuid,
        session_id=session_uuid,
        ai_instance_id=ai_instance_uuid,
    )
    with db.no_autoflush:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == parent_execution_uuid)
            .execution_options(populate_existing=True)
        )
    return result.scalar_one_or_none()


async def _emit_parent_worker_completion_notification(
    *,
    parent_execution_id: str,
    worker_execution_id: str,
    parent_state: object,
    worker_state: object,
    payload: dict[str, object],
    db: AsyncSession,
    result_delivery: dict[str, object] | None = None,
    worker_fact_data: dict[str, object] | None = None,
    enqueue_execution: EnqueueExecution | None = None,
) -> dict[str, object]:
    """Mark parent worker_fact delivery without injecting a model/user-visible wake message.

    The worker_fact journal append is the wake and result owner. Older code also
    published an INPUT_INJECTION_REQUEST with a synthetic user_message such as
    ``Worker [...] has completed...``. That created visible history_actor/user
    bubbles and duplicated the worker_fact result-delivery surface. Keep the
    automatic wake mechanism by relying on the journal signal; suppress the
    user-message injection.
    """

    obs_context = build_delegate_execution_obs_context(
        execution_id=worker_execution_id,
        state=worker_state,
    )
    emit_delegate_obs(
        logger,
        "info",
        "delegate.parent_completion_report.emit_started",
        obs_context,
        stage="parent_completion_report",
        outcome="started",
    )

    parent_status = str(getattr(parent_state, "status", None) or "").strip().lower()
    parent_terminal = is_terminal_execution_status(str(parent_status or "").strip().lower())
    if parent_terminal:
        terminal_continuation_result: dict[str, object] | None = None
        cohort_receipt = (
            worker_fact_data.get("evidence_cohort")
            if isinstance(worker_fact_data, dict)
            else None
        )
        if isinstance(cohort_receipt, dict):
            terminal_continuation_result = {
                "scheduled": False,
                "reason": "evidence_cohort_barrier",
                "cohort_id": cohort_receipt.get("cohort_id"),
                "outstanding_required_count": cohort_receipt.get("outstanding_required_count"),
                "synthesis_status": cohort_receipt.get("synthesis_status"),
                "synthesis_execution_id": cohort_receipt.get("synthesis_execution_id"),
            }
        elif isinstance(worker_fact_data, dict) and worker_fact_data:
            try:
                from kait_os_main.services.execution.worker_fact_continuation_scheduler import (
                    schedule_terminal_parent_worker_fact_continuation,
                )

                terminal_continuation_result = await schedule_terminal_parent_worker_fact_continuation(
                    db=db,
                    parent_state=parent_state,
                    worker_state=worker_state,
                    worker_fact_data=worker_fact_data,
                    enqueue_execution=enqueue_execution,
                )
            except Exception as exc:
                terminal_continuation_result = {
                    "scheduled": False,
                    "reason": type(exc).__name__,
                    "error": str(exc),
                    "retryable": True,
                }
                logger.warning(
                    "[ExecutionRunner] Failed to schedule terminal-parent worker_fact continuation: %s",
                    exc,
                )
        emit_delegate_obs(
            logger,
            "info",
            "delegate.parent_completion_report.input_injection_publish_skipped_parent_terminal",
            obs_context,
            stage="parent_completion_report",
            outcome="skipped",
            suppressed_by="parent_terminal",
            event_name=InternalEventType.INPUT_INJECTION_REQUEST.name,
            event_type=InternalEventType.INPUT_INJECTION_REQUEST.value,
            parent_execution_status=parent_status,
            terminal_parent_continuation=terminal_continuation_result,
        )
        return terminal_continuation_result or {
            "scheduled": False,
            "reason": "terminal_parent_worker_fact_data_missing",
            "retryable": True,
        }

    await _mark_worker_completion_report_published(
        db=db,
        worker_state=worker_state,
        parent_scope_locked_session_id=getattr(parent_state, "session_id", None),
    )
    delivery = dict(result_delivery or {})
    delivery.setdefault("expected_primary_surface", RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT)
    emit_delegate_obs(
        logger,
        "info",
        "delegate.parent_completion_report.input_injection_suppressed_worker_fact_wake",
        obs_context,
        stage="parent_completion_report",
        outcome="suppressed",
        suppressed_by="worker_fact_journal_signal",
        parent_execution_status=parent_status or "unknown",
        expected_primary_surface=delivery.get("expected_primary_surface"),
    )
    emit_delegate_obs(
        logger,
        "info",
        "delegate.parent_completion_report.emit_finished",
        obs_context,
        stage="parent_completion_report",
        outcome="success",
        parent_execution_status=parent_status or "unknown",
        delivery_surface=delivery.get("expected_primary_surface"),
    )
    return {
        "scheduled": False,
        "reason": "active_parent_worker_fact_journal_signal",
    }


def _coerce_utc_datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _isoformat_utc(value: object) -> str | None:
    dt = _coerce_utc_datetime(value)
    return dt.isoformat() if dt is not None else None


def _elapsed_ms_between(started_at: object, completed_at: object) -> int | None:
    started = _coerce_utc_datetime(started_at)
    completed = _coerce_utc_datetime(completed_at)
    if started is None or completed is None:
        return None
    elapsed_ms = int(round((completed - started).total_seconds() * 1000))
    return max(0, elapsed_ms)


def _delegation_caller_cancel_actor(input_data: object, state: object) -> dict[str, object] | None:
    """I/O-free: the delegating AI's own stop of this ticket, or None."""

    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    delegation = metadata.get("delegation") if isinstance(metadata, dict) else None
    error_info = getattr(state, "error_info", None)
    if not is_delegation_caller_cancel(error_info, delegation):
        return None
    return explicit_stop_actor(error_info)


async def _close_caller_cancel_obligation(
    *,
    db: AsyncSession,
    execution_id: str,
    state: object,
    transaction_owned_by_caller: bool = False,
) -> dict[str, object] | None:
    """The AI that stopped its own ticket needs no result: close the obligation.

    Reuses the result-consumption owner (session_continuation_admission), which
    records the durable consumption claim under the parent scope mutex, closes
    the open-ticket obligation and disposes a registered parent wake. Only a
    tracked ticket has an obligation to close: an untracked (``background``) or
    linkage-less ticket is skipped without I/O. Best effort: on failure the
    explicit stop still keeps the terminal parent from being continued
    (worker_fact scheduler), and the ticket stays visible until the parent
    fetches it.

    ``db`` is the runner's session in every terminal hook, and the rest of
    terminalization keeps reading ``state`` synchronously. The claim therefore
    runs in a SAVEPOINT and a failure never rolls the caller back (a rollback
    would expire ``state`` and turn the next attribute read into lazy IO).
    Either way the ticket row is reloaded if the claim left it expired.

    ``transaction_owned_by_caller=True`` (restart worker_fact reconciliation)
    means ``db`` is inside a transaction that holds the caller's locks (Parent
    snapshot scope, worker row ``FOR UPDATE``) until it writes the worker_fact
    and its receipt. The claim then only runs in its SAVEPOINT and never
    commits: committing here would release those locks early, letting a
    concurrent reconciliation of the same worker in. The caller's own commit
    (or rollback) settles the claim together with its receipt. The
    post-commit runtime snapshot event is not published on that path (the
    reconciliation is a restart repair with no live Studio turn waiting on it).
    """

    from kait_os_main.services.execution.session_continuation_admission import (
        claim_delegation_result_consumption_for_user,
        delegation_result_consumption_claim_applicable,
    )

    if not delegation_result_consumption_claim_applicable(getattr(state, "input_data", None)):
        return None
    receipt: dict[str, object] | None = None
    try:
        receipt = await claim_delegation_result_consumption_for_user(
            db=db,
            ticket_id=UUID(str(execution_id)),
            user_id=UUID(str(getattr(state, "user_id", ""))),
            commit=not transaction_owned_by_caller,
            savepoint=True,
        )
    except Exception as exc:  # noqa: BLE001 - never block the worker_fact over the claim
        logger.warning(
            "[ExecutionRunner] Caller-cancel obligation close failed; ticket stays open until fetched: %s error=%s",
            mask_identifier(execution_id),
            exc,
        )
        if not transaction_owned_by_caller:
            await _commit_after_isolated_claim_failure(db=db, execution_id=execution_id)
    await _reload_expired_ticket_row(db=db, execution_id=execution_id, state=state)
    return receipt


async def _commit_after_isolated_claim_failure(*, db: AsyncSession, execution_id: str) -> None:
    """End the caller's transaction after a failed SAVEPOINT claim.

    The savepoint already undid the claim's writes, but the outer transaction
    is still open and may hold the claim's scope lock (the SQLite write mutex
    or a PostgreSQL advisory lock). Commit it: the terminal hooks run after the
    runner's own commit, so nothing else is pending (the success path commits
    the same way).
    """

    commit = getattr(db, "commit", None)
    if not callable(commit):
        return None
    try:
        await commit()
    except Exception as exc:  # noqa: BLE001 - the worker_fact path decides what to do next
        logger.warning(
            "[ExecutionRunner] Could not end the transaction after a failed caller-cancel claim: %s error=%s",
            mask_identifier(execution_id),
            exc,
        )
    return None


async def _reload_expired_ticket_row(*, db: AsyncSession, execution_id: str, state: object) -> None:
    """Reload the mapped ticket row if the claim left attributes expired.

    A savepoint rollback expires what the claim flushed, and even a successful
    claim's UPDATE expires server-generated columns (``updated_at``). The
    terminal tail reads the row synchronously, so load it back now.
    """

    try:
        row_state = sqlalchemy_inspect(state)
    except NoInspectionAvailable:
        return None
    refresh = getattr(db, "refresh", None)
    if not (row_state.persistent and row_state.expired_attributes and callable(refresh)):
        return None
    try:
        await refresh(state)
    except Exception as exc:  # noqa: BLE001 - the worker_fact path decides what to do next
        logger.warning(
            "[ExecutionRunner] Could not reload the ticket row after the caller-cancel claim: %s error=%s",
            mask_identifier(execution_id),
            exc,
        )
    return None


async def append_parent_worker_fact_if_needed(
    *,
    db: AsyncSession,
    execution_id: str,
    state: WorkerResultState,
    enqueue_execution: EnqueueExecution | None = None,
    transaction_owned_by_caller: bool = False,
) -> WorkerFactPublicationReceipt | None:
    """Publish the parent worker_fact for one terminal delegated ticket.

    ``transaction_owned_by_caller=True`` is for callers that hold locks in
    ``db``'s open transaction and commit it themselves (restart worker_fact
    reconciliation): nothing here commits ``db`` on their behalf.
    """
    import kait_os_main.contracts.worker_runtime as worker_runtime_contract
    from kait_os_main.crud.execution import crud_execution_event_journal
    from kait_os_main.db_models.execution_state import ExecutionState
    materialize_result = worker_fact_result_projection.bind_worker_fact_result_materializer(
        worker_runtime_contract
    )

    input_data = getattr(state, "input_data", None)
    caller_cancel_actor = _delegation_caller_cancel_actor(input_data, state)
    if caller_cancel_actor is not None and extract_evidence_cohort_binding(input_data) is None:
        # The delegating AI stopped this ticket itself (ai_network cancel): it
        # needs no parent wake for it (the cohort barrier keeps owning cohort
        # tickets). The worker_fact below stays the durable result record.
        await _close_caller_cancel_obligation(
            db=db,
            execution_id=execution_id,
            state=state,
            transaction_owned_by_caller=transaction_owned_by_caller,
        )
    linkage = extract_delegation_parent_linkage(input_data)
    parent_execution_id = linkage["parent_execution_id"]
    parent_tool_call_id = linkage["parent_tool_call_id"]
    parent_processor_id = linkage["parent_processor_id"]
    obs_context = build_delegate_execution_obs_context(
        execution_id=execution_id,
        state=state,
        input_data=input_data,
    )
    await_parent_notification = should_await_parent_notification(input_data)
    track_in_parent_session = should_track_in_parent_session(input_data)
    result_delivery = extract_result_delivery_metadata(input_data)
    expected_primary_surface = result_delivery.get("expected_primary_surface")
    parent_wake_required = expected_primary_surface == RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
    missing_parent_execution = not bool(parent_execution_id)
    missing_parent_tool_call = not bool(parent_tool_call_id)
    self_linked = parent_execution_id == execution_id
    if not parent_wake_required:
        skip_event = (
            "delegate.worker_fact.non_worker_fact_delivery_surface"
            if track_in_parent_session
            else "delegate.worker_fact.fire_and_forget_no_parent_wake"
        )
        emit_delegate_obs(
            logger,
            "debug",
            skip_event,
            obs_context,
            stage="worker_fact_append",
            outcome="skipped",
            expected_primary_surface=expected_primary_surface,
            missing_parent_execution=missing_parent_execution,
            missing_parent_tool_call=missing_parent_tool_call,
            parent_wake_required=False,
            self_linked=self_linked,
        )
        return None
    if not parent_execution_id or not parent_tool_call_id or parent_execution_id == execution_id:
        emit_delegate_obs(
            logger,
            "warning",
            "delegate.parent_linkage.missing",
            obs_context,
            stage="worker_fact_append",
            outcome="skipped",
            missing_parent_execution=missing_parent_execution,
            missing_parent_tool_call=missing_parent_tool_call,
            parent_wake_required=parent_wake_required,
            self_linked=self_linked,
        )
        return None

    try:
        parent_execution_uuid = UUID(parent_execution_id)
    except (TypeError, ValueError):
        return None

    result = await db.execute(select(ExecutionState).where(ExecutionState.execution_id == parent_execution_uuid))
    parent_state = result.scalar_one_or_none()
    if parent_state is None:
        return None

    # Parent/worker linkage crosses an authority boundary. A child execution may
    # only append into a parent owned by the same account, and the persisted
    # delegation metadata must identify that exact parent/session/AI relation.
    if str(getattr(parent_state, "user_id", "") or "") != str(getattr(state, "user_id", "") or ""):
        emit_delegate_obs(
            logger,
            "warning",
            "delegate.parent_linkage.owner_mismatch",
            obs_context,
            stage="worker_fact_append",
            outcome="denied",
            parent_execution_id=parent_execution_id,
        )
        return None

    delegation = input_data.get("metadata", {}).get("delegation") if isinstance(input_data, dict) and isinstance(input_data.get("metadata"), dict) else None
    if not isinstance(delegation, dict):
        return None
    expected_parent_session_id = str(delegation.get("parent_session_id") or "").strip()
    if expected_parent_session_id and expected_parent_session_id != str(getattr(parent_state, "session_id", "") or ""):
        return None
    expected_caller_ai_id = str(delegation.get("caller_ai_id") or delegation.get("parent_ai_id") or "").strip()
    if expected_caller_ai_id and expected_caller_ai_id != str(getattr(parent_state, "ai_instance_id", "") or ""):
        return None
    expected_target_ai_id = str(delegation.get("target_ai_id") or "").strip()
    if expected_target_ai_id and expected_target_ai_id != str(getattr(state, "ai_instance_id", "") or ""):
        return None

    payload, incomplete_reason = await materialize_result(
        db=db,
        execution_id=execution_id,
        state=state,
    )

    worker_fact_idempotency_key = f"worker_fact:{execution_id}:{str(getattr(state, 'status', '') or '')}"
    result_digest = result_diagnostics.stable_payload_digest(payload)
    emit_delegate_obs(
        logger,
        "info",
        "delegate.worker_fact.append_started",
        obs_context,
        stage="worker_fact_append",
        outcome="started",
        worker_status=str(getattr(state, "status", "") or ""),
    )
    existing_worker_fact = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=parent_execution_id,
        idempotency_key=worker_fact_idempotency_key,
    )
    if existing_worker_fact is not None:
        existing_payload = getattr(existing_worker_fact, "payload", None)
        existing_worker_fact_data = (
            existing_payload.get("data") if isinstance(existing_payload, dict) and isinstance(existing_payload.get("data"), dict) else None
        )
        existing_cohort_metadata = (
            existing_worker_fact_data.get("evidence_cohort")
            if isinstance(existing_worker_fact_data, dict)
            and isinstance(existing_worker_fact_data.get("evidence_cohort"), dict)
            else None
        )
        if existing_cohort_metadata is not None:
            synthesis_execution_id = existing_cohort_metadata.get("synthesis_execution_id")
            try:
                from kait_os_main.services.execution.delegation_evidence_cohort import (
                    EvidenceCohortReceipt,
                )

                recovery_receipt = EvidenceCohortReceipt(
                    cohort_id=UUID(str(existing_cohort_metadata.get("cohort_id"))),
                    slot_id=str(existing_cohort_metadata.get("slot_id") or ""),
                    required=bool(existing_cohort_metadata.get("required", True)),
                    outstanding_required_count=int(existing_cohort_metadata.get("outstanding_required_count") or 0),
                    evidence_state=str(existing_cohort_metadata.get("evidence_state") or ""),
                    contradiction_state=str(existing_cohort_metadata.get("contradiction_state") or ""),
                    synthesis_status=str(existing_cohort_metadata.get("synthesis_status") or ""),
                    synthesis_revision=int(existing_cohort_metadata.get("synthesis_revision") or 0),
                    synthesis_execution_id=UUID(str(synthesis_execution_id)) if synthesis_execution_id else None,
                    claim_acquired=False,
                    schedule_recovery=bool(existing_cohort_metadata.get("schedule_recovery")),
                    completion_owner=str(existing_cohort_metadata.get("completion_owner") or "synthesis"),
                )
                if (
                    recovery_receipt.completion_owner == "manual_collection"
                    and recovery_receipt.outstanding_required_count == 0
                    and recovery_receipt.evidence_state == "ready"
                ):
                    batch_ready_recovery = await schedule_manual_collection_batch_ready_continuation(
                        db=db,
                        parent_state=parent_state,
                        receipt=recovery_receipt,
                    )
                    cast(dict[str, object], existing_worker_fact_data)["manual_collection_batch_ready"] = batch_ready_recovery
                else:
                    synthesis_recovery = await schedule_claimed_evidence_cohort_synthesis(
                        db=db,
                        parent_state=parent_state,
                        receipt=recovery_receipt,
                        allow_existing_claim=True,
                    )
                    cast(dict[str, object], existing_worker_fact_data)["evidence_cohort_synthesis"] = synthesis_recovery
            except (TypeError, ValueError):
                logger.warning(
                    "[ExecutionRunner] Invalid evidence cohort recovery receipt on existing worker_fact: %s",
                    existing_cohort_metadata,
                )
        notification_result: dict[str, object] | None = None
        if await_parent_notification:
            parent_state = await _reload_parent_after_worker_fact_commit(
                db=db,
                parent_state=parent_state,
            )
            if parent_state is None:
                notification_result = {
                    "scheduled": False,
                    "reason": "parent_reload_missing",
                    "retryable": True,
                }
            else:
                notification_result = await _emit_parent_worker_completion_notification(
                    parent_execution_id=parent_execution_id,
                    worker_execution_id=execution_id,
                    parent_state=parent_state,
                    worker_state=state,
                    payload=payload,
                    db=db,
                    result_delivery=result_delivery,
                    worker_fact_data=existing_worker_fact_data if isinstance(existing_worker_fact_data, dict) else {},
                    enqueue_execution=enqueue_execution,
                )
        emit_delegate_obs(
            logger,
            "debug",
            "delegate.worker_fact.append_skipped_existing",
            obs_context,
            stage="worker_fact_append",
            outcome="idempotent_skip",
        )
        return {
            "worker_fact_reconciled": True,
            "fact_state": "existing",
            "notification_state": (
                notification_result.get("reason")
                if isinstance(notification_result, dict)
                else "not_requested"
            ),
            "notification": notification_result,
            "retryable": bool(
                isinstance(notification_result, dict)
                and notification_result.get("retryable")
            ),
        }

    parent_turn_id = extract_execution_turn_id(getattr(parent_state, "input_data", None))
    worker_status = str(getattr(state, "status", "") or "")
    processor_termination = build_processor_termination_payload(
        ProcessorTerminationClass.WORKER_FACT_WAKE,
        details={
            "producer": "worker_delegation",
            "event_type": JOURNAL_EVENT_TYPE_WORKER_FACT,
            "parent_execution_id": parent_execution_id,
            "worker_execution_id": execution_id,
            "tool_call_id": parent_tool_call_id,
            "worker_status": worker_status,
            "await_notification": bool(await_parent_notification),
            "result_delivery": result_delivery,
        },
    )
    worker_started_at = _isoformat_utc(getattr(state, "started_at", None))
    worker_completed_at = _isoformat_utc(getattr(state, "completed_at", None))
    worker_elapsed_ms = _elapsed_ms_between(getattr(state, "started_at", None), getattr(state, "completed_at", None))
    worker_identity = await _load_worker_identity(
        db=db,
        ai_instance_id=getattr(state, "ai_instance_id", None),
    )

    worker_fact_data = {
        "ticket_id": execution_id,
        "parent_execution_id": parent_execution_id,
        "tool_call_id": parent_tool_call_id,
        "tool_name": "delegate_task",
        "processor_id": parent_processor_id,
        "worker_execution_id": execution_id,
        "worker_ai_instance_id": str(getattr(state, "ai_instance_id", "") or ""),
        "worker_status": worker_status,
        "worker_identity": worker_identity,
        "result": payload,
        "worker_started_at": worker_started_at,
        "worker_completed_at": worker_completed_at,
        "worker_elapsed_ms": worker_elapsed_ms,
        "result_digest": result_digest,
        "result_delivery": result_delivery,
        "result_ssot": {
            "owner": "execution_event_journal.worker_fact",
            "scope": "parent_execution",
            "parent_execution_id": parent_execution_id,
            "worker_execution_id": execution_id,
            "tool_call_id": parent_tool_call_id,
            "idempotency_key": worker_fact_idempotency_key,
            "result_digest": result_digest,
            "worker_started_at": worker_started_at,
            "worker_completed_at": worker_completed_at,
            "worker_elapsed_ms": worker_elapsed_ms,
        },
        "processor_termination": processor_termination,
    }
    cohort_receipt = await record_terminal_evidence_and_claim_synthesis(
        db=db,
        worker_state=state,
        worker_fact_data=worker_fact_data,
    )
    worker_fact_transition_reason = RuntimeTransitionReason.JOURNAL_APPEND_REIGNITION
    if cohort_receipt is not None:
        worker_fact_data["evidence_cohort"] = cohort_receipt.as_metadata()
        worker_fact_data["processor_termination"] = build_processor_termination_payload(
            ProcessorTerminationClass.WORKER_FACT_WAKE,
            details={
                **processor_termination["details"],
                "evidence_cohort": cohort_receipt.as_metadata(),
                "resume_parent": False,
                "synthesis_owner": "delegation_evidence_cohort_synthesis",
            },
        )
        worker_fact_transition_reason = RuntimeTransitionReason.JOURNAL_FACT_IGNORED
    elif caller_cancel_actor is not None:
        # Recorded, but it must not re-ignite a running parent: the parent
        # asked for this stop and already knows (runtime wake_facts IGNORE).
        worker_fact_data["caller_cancel"] = {
            "acknowledged": True,
            "actor_id": caller_cancel_actor.get("id"),
            "surface": caller_cancel_actor.get("surface"),
        }
        worker_fact_transition_reason = RuntimeTransitionReason.JOURNAL_FACT_IGNORED
    await append_execution_event_isolated(
        execution_id=parent_execution_id,
        event_type=JOURNAL_EVENT_TYPE_WORKER_FACT,
        data=worker_fact_data,
        session_id=parent_state.session_id,
        ai_instance_id=parent_state.ai_instance_id,
        user_id=parent_state.user_id,
        turn_id=parent_turn_id,
        source="delegation_worker_fact",
        idempotency_key=worker_fact_idempotency_key,
        transition_reason=worker_fact_transition_reason,
    )
    await wait_for_pending_execution_journal_signal_flushes(timeout=1.0)
    if cohort_receipt is not None and cohort_receipt.should_schedule_synthesis:
        synthesis_schedule_result = await schedule_claimed_evidence_cohort_synthesis(
            db=db,
            parent_state=parent_state,
            receipt=cohort_receipt,
        )
        worker_fact_data["evidence_cohort_synthesis"] = synthesis_schedule_result
    elif (
        cohort_receipt is not None
        and cohort_receipt.completion_owner == "manual_collection"
        and cohort_receipt.outstanding_required_count == 0
        and cohort_receipt.evidence_state == "ready"
    ):
        batch_ready_schedule_result = await schedule_manual_collection_batch_ready_continuation(
            db=db,
            parent_state=parent_state,
            receipt=cohort_receipt,
        )
        worker_fact_data["manual_collection_batch_ready"] = batch_ready_schedule_result
    emit_delegate_obs(
        logger,
        "info",
        "delegate.worker_fact.append_committed",
        obs_context,
        stage="worker_fact_append",
        outcome="success",
        worker_status=str(getattr(state, "status", "") or ""),
        incomplete_reason=incomplete_reason,
        summary_present=bool(payload.get("summary")),
        output_present=bool(payload.get("final_output") not in (None, "", [])),
    )

    notification_result = None
    if await_parent_notification:
        parent_state = await _reload_parent_after_worker_fact_commit(
            db=db,
            parent_state=parent_state,
        )
        if parent_state is None:
            notification_result = {
                "scheduled": False,
                "reason": "parent_reload_missing",
                "retryable": True,
            }
        else:
            notification_result = await _emit_parent_worker_completion_notification(
                parent_execution_id=parent_execution_id,
                worker_execution_id=execution_id,
                parent_state=parent_state,
                worker_state=state,
                payload=payload,
                db=db,
                result_delivery=result_delivery,
                worker_fact_data=worker_fact_data,
                enqueue_execution=enqueue_execution,
            )
    return {
        "worker_fact_reconciled": True,
        "fact_state": "appended",
        "notification_state": (
            notification_result.get("reason")
            if isinstance(notification_result, dict)
            else "not_requested"
        ),
        "notification": notification_result,
        "retryable": bool(
            isinstance(notification_result, dict)
            and notification_result.get("retryable")
        ),
    }
