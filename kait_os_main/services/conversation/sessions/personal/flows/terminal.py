"""Personal session terminal processor persistence flow."""

from __future__ import annotations

import ast
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import materialize_cognitive_segments_from_metadata
from kait_os_main.core.common.content import (
    UniversalContent,
    extract_provider_preserved_assistant_content_from_metadata,
    to_content_parts,
)
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    require_verified_projection_coverage,
)
from kait_os_main.core.common.terminal_finality import (
    WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY,
)
from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    capture_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION,
    GOAL_PUBLICATION_HELD_SCHEMA_VERSION,
    JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
    build_goal_publication_held_candidate,
    build_goal_publication_held_idempotency_key,
    project_goal_publication_held_data_for_public,
)
from kait_os_main.schemas.context_keys import ASSISTANT_DURABLE_BOUNDARY_RESET_REQUIRED
from kait_os_main.services.conversation.flow import (
    build_canonical_turn_transcript,
    build_persistable_processor_metadata,
    extract_tool_calls_for_db,
    get_current_turn_runtime,
    normalize_canonical_turn_transcript,
    resolve_ai_instance_name_for_persistence,
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.services.execution.durable_transition_barrier import commit_transition
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.terminal_projection_payload import (
    build_compact_terminal_projection_coverage_fields,
)
from kait_os_main.services.execution.terminal_transition_barrier import (
    ExistingSessionCommitUnitOfWork,
    commit_terminal_projection_transition,
    build_worker_result_consumed_non_projection_transition_spec,
    fresh_unit_of_work_from_session,
    transition_receipt_to_dict,
    worker_result_consumption_participant_verifiers,
)
from kait_os_main.utils.json_utils import clone_json_value

from .response import (
    _has_renderable_response_metadata,
    upsert_personal_terminal_assistant_message,
)

_PROVIDER_REASONING_PART_TYPES = frozenset({"thinking", "reasoning", "redacted_thinking"})

logger = logging.getLogger(__name__)


def _consume_requested_assistant_boundary_reset(
    *,
    owner: Any,
    pipeline_state: dict[str, Any] | None,
) -> None:
    if not isinstance(pipeline_state, dict):
        return
    if not bool(pipeline_state.pop(ASSISTANT_DURABLE_BOUNDARY_RESET_REQUIRED, False)):
        return
    if bool(getattr(owner, "_assistant_durable_boundary_reset_applied", False)):
        owner._assistant_durable_boundary_reset_applied = False
        return
    reset_boundary = getattr(owner, "_reset_personal_stream_progress_boundary", None)
    if callable(reset_boundary):
        reset_boundary()
        owner._assistant_durable_boundary_reset_applied = False
        return
    owner._current_assistant_message_id = None
    owner._assistant_durable_boundary_reset_applied = False

def _build_no_terminal_renderable_fallback(
    *,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    log: Any,
) -> dict[str, Any] | None:
    has_response_content = has_visible_content(full_ai_response)
    has_renderable_metadata = _has_renderable_response_metadata(response_metadata)
    if not has_response_content and not has_renderable_metadata:
        return None

    fallback_metadata = clone_json_value(response_metadata) if isinstance(response_metadata, dict) else {}
    cognitive_segments = materialize_cognitive_segments_from_metadata(fallback_metadata)
    if cognitive_segments:
        cognitive_segments = clone_json_value(cognitive_segments)
    elif isinstance(override_cognitive_segments, list):
        cognitive_segments = clone_json_value(override_cognitive_segments)
    else:
        cognitive_segments = None

    preserved_content = extract_provider_preserved_assistant_content_from_metadata(fallback_metadata)
    fallback_output = preserved_content if has_visible_content(preserved_content) else full_ai_response if has_response_content else None
    canonical_turn_transcript = build_canonical_turn_transcript(
        assistant_output=fallback_output,
        cognitive_segments=cognitive_segments,
        existing_canonical_turn_transcript=fallback_metadata.get("canonical_turn_transcript"),
    )
    if canonical_turn_transcript:
        fallback_metadata["canonical_turn_transcript"] = clone_json_value(canonical_turn_transcript)
    return {
        "processor_name": "__no_terminal_renderable_fallback__",
        "processor_id": "__no_terminal_renderable_fallback__",
        "step": -2,
        "output": resolve_assistant_content_from_canonical_turn_transcript(
            canonical_turn_transcript=canonical_turn_transcript,
            fallback_content=fallback_output,
        ),
        "metadata": fallback_metadata,
        "config": {},
    }


def _extend_verified_projection_coverage_receipts_from_metadata(
    *,
    response_metadata: dict[str, Any] | None,
    projection_coverage_receipts: list[dict[str, Any]] | None,
) -> None:
    if projection_coverage_receipts is None:
        return
    metadata = response_metadata if isinstance(response_metadata, dict) else {}
    raw_receipts = metadata.get("projection_coverage_receipts")
    final_receipt = metadata.get("projection_coverage_receipt")
    candidates = raw_receipts if isinstance(raw_receipts, list) else []
    if not candidates and isinstance(final_receipt, dict):
        candidates = [final_receipt]
    if not candidates:
        raise ValueError("Drained terminal persistence is missing projection coverage receipts")
    if isinstance(final_receipt, dict) and final_receipt != candidates[-1]:
        raise ValueError("Drained terminal projection receipt packet final/list mismatch")
    for coverage_receipt in candidates:
        require_verified_projection_coverage(
            coverage_receipt,
            require_persisted_rows=True,
        )
        projection_coverage_receipts.append(clone_json_value(coverage_receipt))


def _log_no_terminal_processors(
    *,
    is_interrupted: bool,
    response_metadata: dict[str, Any] | None,
    current_assistant_message_id: UUID | None,
    log: Any,
) -> UUID | None:
    already_persisted_by_stream_progress = (
        is_interrupted
        and isinstance(response_metadata, dict)
        and bool(response_metadata.get("stream_progress_already_persisted"))
    )
    if already_persisted_by_stream_progress:
        log.info(
            "[ConversationService] No terminal processors - interrupted stream progress already persisted via %s; "
            "terminal persistence drained to avoid duplicate assistant message",
            response_metadata.get("stream_progress_persistence_source")
            or "assistant_stream_progress",
        )
    else:
        log.info("🔄 No terminal processors - volatile streaming mode (no assistant messages saved)")
    return current_assistant_message_id


def _resolve_effective_terminal_processors(
    *,
    terminal_processors: list[dict[str, Any]],
    is_interrupted: bool,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    log: Any,
) -> tuple[list[dict[str, Any]], str | None, float]:
    synthesize_started = time.perf_counter()
    effective_terminal_processors = list(terminal_processors or [])
    synthesized_reason: str | None = None
    if not effective_terminal_processors and is_interrupted:
        synthesized = build_interrupted_fallback_terminal(
            full_ai_response=full_ai_response,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            interrupt_reason=interrupt_reason,
        )
        if synthesized:
            effective_terminal_processors = [synthesized]
            synthesized_reason = "interrupted_fallback"
            log.info(
                "[ConversationService] 🛡️ Synthesized interrupted fallback terminal processor (reason=%s)",
                interrupt_reason or "unknown",
            )

    if not effective_terminal_processors:
        synthesized = _build_no_terminal_renderable_fallback(
            full_ai_response=full_ai_response,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            has_visible_content=has_visible_content,
            log=log,
        )
        if synthesized:
            effective_terminal_processors = [synthesized]
            synthesized_reason = "no_terminal_renderable_fallback"
            log.info("[ConversationService] 🛡️ Synthesized no-terminal renderable fallback terminal processor")

    return effective_terminal_processors, synthesized_reason, (time.perf_counter() - synthesize_started) * 1000


async def _save_effective_terminal_processors(
    *,
    repo: MessageRepository,
    effective_terminal_processors: list[dict[str, Any]],
    session_id: UUID,
    ai_instance_id: UUID,
    ai_instance_name: str,
    full_ai_response: UniversalContent,
    processing_time_ms: int,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool,
    interrupt_reason: str | None,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    user_uuid: UUID | None,
    current_assistant_message_id: UUID | None,
    projection_coverage_receipts: list[dict[str, Any]] | None,
    log: Any,
) -> tuple[UUID | None, int, int, float]:
    log.info("✅ Saving %s terminal processor(s) as assistant messages", len(effective_terminal_processors))
    next_current_assistant_id = current_assistant_message_id
    terminal_dedupe_state: dict[str, Any] = {}
    saved_count = 0
    skipped_count = 0
    save_started = time.perf_counter()
    for idx, terminal_proc in enumerate(effective_terminal_processors):
        is_last_terminal = idx == (len(effective_terminal_processors) - 1)
        saved_id, next_current_assistant_id = await _save_single_terminal_processor(
            repo=repo,
            terminal_proc=terminal_proc,
            terminal_index=idx,
            is_last_terminal=is_last_terminal,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            ai_instance_name=ai_instance_name,
            full_ai_response=full_ai_response,
            processing_time_ms=processing_time_ms,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            has_visible_content=has_visible_content,
            user_uuid=user_uuid,
            projection_coverage_receipts=projection_coverage_receipts,
            current_assistant_message_id=next_current_assistant_id,
            terminal_dedupe_state=terminal_dedupe_state,
            log=log,
        )
        if saved_id:
            saved_count += 1
            log.info("  ✅ Terminal processor saved: %s (step %s) (id=%s)", terminal_proc["processor_name"], terminal_proc["step"], saved_id)
        else:
            skipped_count += 1
            log.info("  ℹ️ Terminal processor skipped (no renderable assistant output): %s (step %s)", terminal_proc["processor_name"], terminal_proc["step"])
    return next_current_assistant_id, saved_count, skipped_count, (time.perf_counter() - save_started) * 1000


async def persist_personal_terminal_processors(
    *,
    repo: MessageRepository,
    terminal_processors: list[dict[str, Any]],
    is_interrupted: bool,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    ai_instance_name: str,
    ai_instance_id: UUID,
    processing_time_ms: int,
    session_id: UUID,
    user_uuid: UUID | None,
    current_assistant_message_id: UUID | None,
    projection_coverage_receipts: list[dict[str, Any]] | None = None,
    log: Any,
) -> UUID | None:
    total_started = time.perf_counter()
    effective_terminal_processors: list[dict[str, Any]] = []
    synthesized_reason: str | None = None
    synthesize_ms = 0.0
    saved_count = 0
    skipped_count = 0
    save_processors_ms = 0.0
    status = "ok"
    error_type: str | None = None
    try:
        effective_terminal_processors, synthesized_reason, synthesize_ms = _resolve_effective_terminal_processors(
            terminal_processors=terminal_processors,
            is_interrupted=is_interrupted,
            full_ai_response=full_ai_response,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            interrupt_reason=interrupt_reason,
            build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
            has_visible_content=has_visible_content,
            log=log,
        )
        if not effective_terminal_processors:
            if (
                is_interrupted
                and isinstance(response_metadata, dict)
                and bool(response_metadata.get("stream_progress_already_persisted"))
            ):
                _extend_verified_projection_coverage_receipts_from_metadata(
                    response_metadata=response_metadata,
                    projection_coverage_receipts=projection_coverage_receipts,
                )
            skipped_count = len(terminal_processors or [])
            return _log_no_terminal_processors(
                is_interrupted=is_interrupted,
                response_metadata=response_metadata,
                current_assistant_message_id=current_assistant_message_id,
                log=log,
            )
        current_assistant_message_id, saved_count, skipped_count, save_processors_ms = await _save_effective_terminal_processors(
            repo=repo,
            effective_terminal_processors=effective_terminal_processors,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            ai_instance_name=ai_instance_name,
            full_ai_response=full_ai_response,
            processing_time_ms=processing_time_ms,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            has_visible_content=has_visible_content,
            user_uuid=user_uuid,
            projection_coverage_receipts=projection_coverage_receipts,
            current_assistant_message_id=current_assistant_message_id,
            log=log,
        )
        return current_assistant_message_id
    except Exception as exc:
        status = "error"
        error_type = type(exc).__name__
        raise
    finally:
        emit_execution_trace(
            "conversation.terminal_processors_persistence_timing",
            status=status,
            session_id=str(session_id),
            ai_instance_id=str(ai_instance_id),
            input_terminal_processor_count=len(terminal_processors or []),
            effective_terminal_processor_count=len(effective_terminal_processors),
            saved_count=saved_count,
            skipped_count=skipped_count,
            synthesized_reason=synthesized_reason,
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            synthesize_ms=round(synthesize_ms, 3),
            save_processors_ms=round(save_processors_ms, 3),
            total_ms=round((time.perf_counter() - total_started) * 1000, 3),
            error_type=error_type,
        )


def _resolve_goal_publication_runtime(*, owner: Any, request: Any):
    """Resolve only the turn runtime proven to own this exact request object."""

    ambient = get_current_turn_runtime()
    if ambient is not None and ambient.source_request_identity == id(request):
        return ambient
    retained = getattr(owner, "_current_turn_runtime_state", None)
    if retained is not None and retained.source_request_identity == id(request):
        return retained
    return None


async def _evaluate_goal_publication_before_commit(
    *,
    owner: Any,
    request: Any,
    session_id: UUID,
):
    from kait_os_main.services.execution.goal_finalization_gate import GoalFinalizationGate

    runtime = _resolve_goal_publication_runtime(owner=owner, request=request)

    decision = await GoalFinalizationGate().evaluate_publication(
        owner.db,
        world_session_id=getattr(request, "world_session_id", None),
        user_id=getattr(owner, "_user_uuid", None),
        session_id=session_id,
        execution_id=getattr(owner, "_current_execution_id", None),
    )
    if runtime is not None:
        runtime.goal_publication_reason = decision.reason
        goal = decision.goal if isinstance(decision.goal, dict) else {}
        runtime.goal_publication_goal_id = str(goal.get("goal_id") or "").strip() or None
    return decision


async def _append_goal_publication_held(
    *,
    owner: Any,
    request: Any,
    session_id: UUID,
    decision: Any,
    candidate: dict[str, Any],
    worker_wait_terminal_authority: dict[str, Any] | None = None,
) -> None:
    execution_id = str(getattr(owner, "_current_execution_id", None) or "").strip()
    if not execution_id:
        raise ValueError("Goal publication hold requires execution_id")
    turn_id = str(getattr(owner, "_current_turn_id", None) or "").strip() or None
    goal = decision.goal if isinstance(getattr(decision, "goal", None), dict) else {}
    cohort_hold = (
        goal.get("delegation_evidence_cohort")
        if isinstance(goal.get("delegation_evidence_cohort"), dict)
        else None
    )
    receipt = {
        "schema_version": GOAL_PUBLICATION_HELD_SCHEMA_VERSION,
        "status": "held",
        "reason": str(getattr(decision, "reason", None) or "goal_nonterminal"),
        "goal_id": str(goal.get("goal_id") or "").strip() or None,
        "goal_status": str(goal.get("status") or "active").strip().lower() or "active",
        "assistant_projection_committed": False,
        "visibility_classification": GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION,
        "candidate": clone_json_value(candidate),
    }
    if cohort_hold is not None:
        receipt["goal_status"] = "not_applicable"
        receipt["delegation_evidence_cohort"] = clone_json_value(cohort_hold)
    if isinstance(worker_wait_terminal_authority, dict):
        receipt[WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY] = clone_json_value(
            worker_wait_terminal_authority
        )
    receipt = {key: value for key, value in receipt.items() if value is not None}
    await append_execution_event(
        owner.db,
        execution_id=execution_id,
        event_type=JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
        source="conversation_goal_publication_barrier",
        session_id=session_id,
        ai_instance_id=request.ai_instance_id,
        user_id=getattr(owner, "_user_uuid", None),
        turn_id=turn_id,
        data=receipt,
        idempotency_key=build_goal_publication_held_idempotency_key(
            execution_id=execution_id,
            turn_id=turn_id,
        ),
    )
    runtime = _resolve_goal_publication_runtime(owner=owner, request=request)
    if runtime is not None:
        runtime.goal_publication_receipt = project_goal_publication_held_data_for_public(receipt)


def _resolve_terminal_projection_assistant_message_id(
    coverage_receipt: dict[str, Any],
) -> str:
    """Resolve the durable row that owns the terminal assistant projection.

    Canonical transcript persistence returns the first row as its update anchor,
    while a completed tool-recursive turn can append the user-visible final
    assistant response many rows later. The terminal marker must identify that
    final assistant row, not the repository's first-row update anchor.
    """
    canonical_turn_transcript = coverage_receipt.get("canonical_turn_transcript")
    persisted_rows = coverage_receipt.get("persisted_rows")
    if (
        not isinstance(canonical_turn_transcript, list)
        or not isinstance(persisted_rows, list)
        or len(canonical_turn_transcript) != len(persisted_rows)
    ):
        raise ValueError(
            "Personal terminal projection receipt must align persisted rows with the canonical transcript"
        )

    for transcript_row, persisted_row in reversed(
        list(zip(canonical_turn_transcript, persisted_rows, strict=True))
    ):
        if not isinstance(transcript_row, dict):
            continue
        if str(transcript_row.get("role") or "").strip().lower() != "assistant":
            continue
        final_message_id = (
            str(persisted_row.get("message_id") or "").strip()
            if isinstance(persisted_row, dict)
            else ""
        )
        if final_message_id:
            return final_message_id
        raise ValueError(
            "Personal terminal projection receipt is missing the terminal assistant message identity"
        )

    raise ValueError("Personal terminal projection receipt contains no assistant row")


def _build_goal_publication_held_candidate(
    *,
    terminal_processors: list[dict[str, Any]],
    is_interrupted: bool,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    log: Any,
) -> dict[str, Any]:
    effective_terminal_processors, _, _ = _resolve_effective_terminal_processors(
        terminal_processors=terminal_processors,
        is_interrupted=is_interrupted,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
        has_visible_content=has_visible_content,
        log=log,
    )
    if not effective_terminal_processors:
        raise ValueError("Goal publication hold requires a renderable terminal candidate")
    terminal_proc = effective_terminal_processors[-1]
    _, _, _, assistant_output, canonical_turn_transcript = _resolve_single_terminal_persistence_payload(
        terminal_proc=terminal_proc,
        is_last_terminal=True,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        is_interrupted=is_interrupted,
        has_visible_content=has_visible_content,
        log=log,
    )
    if not canonical_turn_transcript:
        raise ValueError("Goal publication hold candidate produced no canonical transcript")
    return build_goal_publication_held_candidate(
        canonical_turn_transcript=canonical_turn_transcript,
        terminal_kind="interrupted" if is_interrupted else "completed",
        visible_content_present=has_visible_content(assistant_output),
    )


async def _hold_goal_publication_before_terminal_commit(
    *,
    owner: Any,
    request: Any,
    session_id: UUID,
    terminal_processors: list[dict[str, Any]],
    is_interrupted: bool,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    worker_wait_terminal_authority: dict[str, Any] | None,
    log: Any,
) -> bool:
    # Interrupted turns are failure-boundary facts, not candidate answers. They
    # must still seal durable stream progress and commit the terminal marker.
    if is_interrupted:
        return False
    decision = await _evaluate_goal_publication_before_commit(
        owner=owner,
        request=request,
        session_id=session_id,
    )
    if decision.may_publish:
        return False
    candidate = _build_goal_publication_held_candidate(
        terminal_processors=terminal_processors,
        is_interrupted=False,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
        has_visible_content=has_visible_content,
        log=log,
    )
    await _append_goal_publication_held(
        owner=owner,
        request=request,
        session_id=session_id,
        decision=decision,
        candidate=candidate,
        worker_wait_terminal_authority=worker_wait_terminal_authority,
    )
    return True


async def _suppress_consumed_worker_result_terminal_projection(
    *,
    owner: Any,
    request: Any,
    session_id: UUID,
    is_interrupted: bool,
) -> bool:
    """Commit a normal silent terminal predecessor if manual fetch won the RUNNING race."""

    if is_interrupted:
        return False
    metadata = request.metadata if isinstance(request.metadata, dict) else None
    if not isinstance(metadata, dict):
        return False
    if str(metadata.get("source") or "").strip() != "worker_fact_terminal_parent_continuation":
        return False
    linkage = metadata.get("worker_fact_terminal_parent_continuation")
    if not isinstance(linkage, dict):
        return False
    execution_id = str(getattr(owner, "_current_execution_id", None) or "").strip()
    worker_execution_id = str(
        linkage.get("worker_execution_id") or linkage.get("ticket_id") or ""
    ).strip()
    linked_continuation_id = str(
        linkage.get("continuation_execution_id") or linkage.get("execution_id") or ""
    ).strip()
    parent_execution_id = str(linkage.get("parent_execution_id") or "").strip()
    if not execution_id or not worker_execution_id:
        return False
    if not parent_execution_id:
        raise ValueError("Worker-result non-projection linkage is missing the original parent")
    if linked_continuation_id and linked_continuation_id != execution_id:
        raise ValueError("Worker-result non-projection linkage targets another execution")

    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
    from kait_os_main.services.execution.session_continuation_admission import (
        load_delegation_result_consumption_authority,
    )

    continuation_uuid, parent_uuid, worker_uuid = _parse_worker_result_linkage_ids(
        execution_id=execution_id,
        parent_execution_id=parent_execution_id,
        worker_execution_id=worker_execution_id,
    )

    continuation_state = await owner.db.get(ExecutionState, continuation_uuid)
    parent_state = await owner.db.get(ExecutionState, parent_uuid)
    worker_state = await owner.db.get(ExecutionState, worker_uuid)
    if continuation_state is None or parent_state is None or worker_state is None:
        return False
    if str(getattr(continuation_state, "status", "")) != str(ExecutionStatus.RUNNING):
        return False
    if (
        getattr(continuation_state, "user_id", None) != getattr(parent_state, "user_id", None)
        or getattr(continuation_state, "session_id", None) != getattr(parent_state, "session_id", None)
        or getattr(continuation_state, "ai_instance_id", None)
        != getattr(parent_state, "ai_instance_id", None)
        or str(getattr(continuation_state, "session_id", "") or "") != str(session_id)
        or str(getattr(continuation_state, "ai_instance_id", "") or "")
        != str(request.ai_instance_id)
    ):
        raise ValueError("Worker-result non-projection continuation scope does not match its parent")
    _parent_state, _worker_state, consumed = (
        await load_delegation_result_consumption_authority(
            owner.db,
            parent_state=parent_state,
            worker_state=worker_state,
        )
    )
    if not consumed:
        return False

    turn_id = str(getattr(owner, "_current_turn_id", None) or "").strip() or None
    fresh_unit_of_work = getattr(owner, "unit_of_work", None)
    if fresh_unit_of_work is None:
        fresh_unit_of_work = fresh_unit_of_work_from_session(owner.db)
    barrier_uow = ExistingSessionCommitUnitOfWork(
        owner.db,
        fresh_unit_of_work=fresh_unit_of_work,
    )
    receipt = await commit_transition(
        build_worker_result_consumed_non_projection_transition_spec(
            execution_id=execution_id,
            session_id=session_id,
            user_id=getattr(owner, "_user_uuid", None),
            ai_instance_id=request.ai_instance_id,
            turn_id=turn_id,
            worker_execution_id=worker_execution_id,
        ),
        unit_of_work=barrier_uow,
        participant_verifiers=worker_result_consumption_participant_verifiers(
            continuation_execution_id=execution_id,
            worker_execution_id=worker_execution_id,
        ),
    )
    owner._terminal_transition_commit_owned = barrier_uow.commit_scope_entered
    runtime = _resolve_goal_publication_runtime(owner=owner, request=request)
    if runtime is not None:
        runtime.terminal_transition_receipt = transition_receipt_to_dict(receipt)
    return True


def _parse_worker_result_linkage_ids(
    *,
    execution_id: str,
    parent_execution_id: str,
    worker_execution_id: str,
) -> tuple[UUID, UUID, UUID]:
    try:
        return (
            UUID(execution_id),
            UUID(parent_execution_id),
            UUID(worker_execution_id),
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(
            "Worker-result non-projection linkage has invalid execution identity"
        ) from exc


async def _persist_personal_terminal_and_marker(
    *,
    owner: Any,
    request: Any,
    repo: MessageRepository,
    session_id: UUID,
    full_ai_response: UniversalContent,
    persistable_processors: list[dict[str, Any]],
    processing_time_ms: int,
    response_metadata: dict[str, Any],
    override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool,
    interrupt_reason: str | None,
    worker_wait_terminal_authority: dict[str, Any] | None,
    ai_instance_name: str,

    final_synthesis_input_cursor: dict[str, Any] | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    persist_terminal_processors: Callable[..., Awaitable[UUID | None]],
    log: Any,
) -> None:
    # A held publication is not a reason to destroy the turn. This branch used
    # to `return` here, before `persist_terminal_processors` was ever called, so
    # an answer the Owner had already read on screen left no `chat_messages` row
    # at all and vanished on refresh (session 54119af8, execution b6763bd0).
    # The hold governs *publication finality*, not whether the turn is durable:
    # we still write the assistant row, and only skip the terminal projection
    # transition commit that would claim the publication is final.
    publication_held = await _hold_goal_publication_before_terminal_commit(
        owner=owner,
        request=request,
        session_id=session_id,
        terminal_processors=list(persistable_processors or []),
        is_interrupted=is_interrupted,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
        has_visible_content=has_visible_content,
        worker_wait_terminal_authority=worker_wait_terminal_authority,
        log=log,
    )

    projection_coverage_receipts: list[dict[str, Any]] = []
    if not publication_held and await _suppress_consumed_worker_result_terminal_projection(
        owner=owner,
        request=request,
        session_id=session_id,
        is_interrupted=is_interrupted,
    ):
        return

    owner._current_assistant_message_id = await persist_terminal_processors(
        repo=repo,
        terminal_processors=list(persistable_processors or []),
        is_interrupted=is_interrupted,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
        has_visible_content=has_visible_content,
        ai_instance_name=ai_instance_name,
        ai_instance_id=request.ai_instance_id,
        processing_time_ms=processing_time_ms,
        session_id=session_id,
        user_uuid=owner._user_uuid,
        current_assistant_message_id=owner._current_assistant_message_id,
        projection_coverage_receipts=projection_coverage_receipts,
        log=log,
    )
    if not projection_coverage_receipts:
        if publication_held:
            # The hold receipt in the journal already carries the candidate body,
            # so a missing projection receipt must not crash the turn. Report the
            # gate instead of silently returning like the old code did.
            _emit_hold_without_receipt_warning(log=log, session_id=session_id)
            return
        raise ValueError("Personal terminal persistence produced no projection coverage receipt")
    for coverage_receipt in projection_coverage_receipts:
        require_verified_projection_coverage(
            coverage_receipt,
            require_persisted_rows=True,
        )

    if publication_held:
        # The assistant row above is durable and the hold receipt already records
        # `assistant_projection_committed=False`. Committing the terminal
        # projection transition here would publish a second, contradictory
        # marker for the same turn, so the hold owns the terminal state.
        return

    terminal_receipt = _build_personal_terminal_receipt(
        projection_coverage_receipts=projection_coverage_receipts,
        is_interrupted=is_interrupted,
        final_synthesis_input_cursor=final_synthesis_input_cursor,
        worker_wait_terminal_authority=worker_wait_terminal_authority,
    )
    await _commit_terminal_projection_transition(
        owner=owner,
        request=request,
        session_id=session_id,
        terminal_receipt=terminal_receipt,
    )


def _emit_hold_without_receipt_warning(*, log: Any, session_id: UUID) -> None:
    """Report a held turn that produced no assistant projection receipt.

    `log` is a caller-supplied object; some call sites pass a minimal stub that
    only exposes `info`. A diagnostic must never turn a recoverable hold into a
    crash, so the level degrades instead of raising AttributeError.
    """
    message = (
        "[ConversationService] Goal publication hold persisted no assistant projection "
        "receipt; journal hold candidate remains the recovery source (session=%s)"
    )
    emit = getattr(log, "warning", None)
    if not callable(emit):
        emit = getattr(log, "info", None)
    if not callable(emit):
        emit = logger.warning
    emit(message, session_id)


def _build_personal_terminal_receipt(
    *,
    projection_coverage_receipts: list[dict[str, Any]],
    is_interrupted: bool,
    final_synthesis_input_cursor: dict[str, Any] | None,
    worker_wait_terminal_authority: dict[str, Any] | None,
) -> dict[str, Any]:
    final_coverage_receipt = clone_json_value(projection_coverage_receipts[-1])
    final_message_id = _resolve_terminal_projection_assistant_message_id(
        final_coverage_receipt
    )
    canonical_turn_transcript = clone_json_value(
        final_coverage_receipt.get("canonical_turn_transcript")
    )
    coverage_fields = build_compact_terminal_projection_coverage_fields(
        projection_coverage_receipts,
        canonical_turn_transcript=canonical_turn_transcript,
    )
    return {
        "status": "interrupted" if is_interrupted else "completed",
        "message_id": final_message_id,
        "content": resolve_assistant_content_from_canonical_turn_transcript(
            canonical_turn_transcript=canonical_turn_transcript,
            fallback_content=None,
        ),
        "canonical_turn_transcript": canonical_turn_transcript,
        **coverage_fields,
        FINAL_SYNTHESIS_INPUT_CURSOR_KEY: clone_json_value(final_synthesis_input_cursor),
        WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY: (
            clone_json_value(worker_wait_terminal_authority)
            if isinstance(worker_wait_terminal_authority, dict)
            else None
        ),
    }


async def _persist_personal_session_response_once(
    *,
    owner: Any, request: Any, personal_session: Any, session_id: UUID,
    full_ai_response: UniversalContent, persistable_processors: list[dict[str, Any]],
    processing_time_ms: int, response_metadata: dict[str, Any],
    pipeline_state: dict[str, Any] | None, override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool, interrupt_reason: str | None,
    worker_wait_terminal_authority: dict[str, Any] | None, ai_instance_name: str,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],

    final_synthesis_input_cursor: dict[str, Any] | None,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    persist_terminal_processors: Callable[..., Awaitable[UUID | None]], log: Any,
) -> UUID | None:
    total_started = time.perf_counter()
    timings: dict[str, float] = {}
    status = "ok"
    error_type: str | None = None
    pending_id: UUID | None = None

    def _mark_timing(name: str, started_at: float) -> None:
        timings[name] = round((time.perf_counter() - started_at) * 1000, 3)

    try:
        phase_started = time.perf_counter()
        await owner._upsert_personal_session_metadata(personal_session=personal_session, request=request)
        _mark_timing("upsert_session_metadata_ms", phase_started)

        phase_started = time.perf_counter()
        final_user_message, final_user_metadata = await owner._build_final_user_message_for_personal_session(
            request=request,
            pipeline_state=pipeline_state,
        )
        _mark_timing("build_final_user_message_ms", phase_started)

        phase_started = time.perf_counter()
        _consume_requested_assistant_boundary_reset(owner=owner, pipeline_state=pipeline_state)
        repo = MessageRepository(owner.db)
        _mark_timing("repo_init_and_boundary_reset_ms", phase_started)

        phase_started = time.perf_counter()
        pending_id = await owner._persist_or_update_personal_user_message(
            repo=repo,
            request=request,
            session_id=session_id,
            final_user_message=final_user_message,
            final_user_metadata=final_user_metadata,
            has_terminal_processors=bool(persistable_processors),
        )
        _mark_timing("persist_or_update_user_message_ms", phase_started)

        phase_started = time.perf_counter()
        await _persist_personal_terminal_and_marker(
            owner=owner,
            request=request,
            repo=repo,
            session_id=session_id,
            full_ai_response=full_ai_response,
            persistable_processors=persistable_processors,
            processing_time_ms=processing_time_ms,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            ai_instance_name=ai_instance_name,

            worker_wait_terminal_authority=worker_wait_terminal_authority,

            final_synthesis_input_cursor=final_synthesis_input_cursor,
            build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
            has_visible_content=has_visible_content,
            persist_terminal_processors=persist_terminal_processors,
            log=log,
        )
        _mark_timing("persist_terminal_and_marker_ms", phase_started)
        return pending_id
    except Exception as exc:
        status = "error"
        error_type = type(exc).__name__
        raise
    finally:
        emit_execution_trace(
            "conversation.personal_persistence_once_timing",
            status=status,
            session_id=str(session_id),
            ai_instance_id=str(getattr(request, "ai_instance_id", "") or "") or None,
            persistable_processor_count=len(persistable_processors or []),
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            pending_user_message_updated=bool(pending_id),
            total_ms=round((time.perf_counter() - total_started) * 1000, 3),
            error_type=error_type,
            **timings,
        )


async def _prepare_personal_persistence(
    *, owner: Any, request: Any, ai_instance: Any, session_id: UUID,
) -> tuple[Any, str, dict[str, float]]:
    timings: dict[str, float] = {}
    phase_started = time.perf_counter()
    personal_session = await owner._get_personal_session(session_id)
    timings["get_personal_session_ms"] = round((time.perf_counter() - phase_started) * 1000, 3)
    phase_started = time.perf_counter()
    ai_instance_name = resolve_ai_instance_name_for_persistence(ai_instance=ai_instance, request=request)
    timings["resolve_ai_instance_name_ms"] = round((time.perf_counter() - phase_started) * 1000, 3)
    return personal_session, ai_instance_name, timings


def _emit_personal_persistence_timing(
    *, status: str, session_id: UUID, request: Any, persistable_processors: list[dict[str, Any]],
    is_interrupted: bool, interrupt_reason: str | None, owner: Any, commit_ms: float,
    rollback_ms: float, failsafe_ms: float, total_started: float, error_type: str | None,
    timings: dict[str, float],
) -> None:
    emit_execution_trace(
        "conversation.personal_persistence_timing",
        status=status,
        session_id=str(session_id),
        ai_instance_id=str(getattr(request, "ai_instance_id", "") or "") or None,
        persistable_processor_count=len(persistable_processors or []),
        is_interrupted=is_interrupted,
        interrupt_reason=interrupt_reason,
        terminal_persisted=bool(getattr(owner, "_terminal_persisted", False)),
        commit_ms=round(commit_ms, 3),
        rollback_ms=round(rollback_ms, 3),
        failsafe_ms=round(failsafe_ms, 3),
        total_ms=round((time.perf_counter() - total_started) * 1000, 3),
        error_type=error_type,
        **timings,
    )


async def handle_personal_session_response(
    *, owner: Any, request: Any, ai_instance: Any, session_id: UUID,
    full_ai_response: UniversalContent, persistable_processors: list[dict[str, Any]],
    processing_time_ms: int, response_metadata: dict[str, Any],
    pipeline_state: dict[str, Any] | None, override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool, interrupt_reason: str | None,
    build_interrupted_fallback_terminal: Callable[..., dict[str, Any] | None],
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    persist_terminal_processors: Callable[..., Awaitable[UUID | None]], log: Any,
    worker_wait_terminal_authority: dict[str, Any] | None = None,
) -> bool:
    total_started = time.perf_counter()
    status, error_type = "ok", None
    commit_ms = rollback_ms = failsafe_ms = 0.0
    personal_session, ai_instance_name, timings = await _prepare_personal_persistence(
        owner=owner, request=request, ai_instance=ai_instance, session_id=session_id
    )

    final_synthesis_input_cursor = capture_final_synthesis_input_cursor(
        pipeline_state,
        expected_execution_id=getattr(owner, "_current_execution_id", None),
    )

    async def _persist_once() -> UUID | None:
        return await _persist_personal_session_response_once(
            owner=owner, request=request, personal_session=personal_session, session_id=session_id,
            full_ai_response=full_ai_response, persistable_processors=persistable_processors,
            processing_time_ms=processing_time_ms, response_metadata=response_metadata,
            pipeline_state=pipeline_state, override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted, interrupt_reason=interrupt_reason, ai_instance_name=ai_instance_name,

            worker_wait_terminal_authority=worker_wait_terminal_authority,

            final_synthesis_input_cursor=final_synthesis_input_cursor,
            build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
            has_visible_content=has_visible_content, persist_terminal_processors=persist_terminal_processors, log=log,
        )

    try:
        phase_started = time.perf_counter()
        pending_id, error = await owner._persist_personal_response_with_retry(
            persist_once=_persist_once, session_id=session_id, ai_instance_id=request.ai_instance_id,
        )
        timings["persist_with_retry_ms"] = round((time.perf_counter() - phase_started) * 1000, 3)
        if error is None:
            if not bool(getattr(owner, "_terminal_transition_commit_owned", False)):
                phase_started = time.perf_counter()
                await owner.db.commit()
                commit_ms = (time.perf_counter() - phase_started) * 1000
            owner._terminal_persisted = True
            log.info("✅ 개인 세션 메시지 저장 완료: %s", session_id)
            if pending_id:
                owner._pending_user_message = None
            return bool(getattr(owner, "_terminal_persisted", False))
        status, error_type = "error", type(error).__name__
        log.error("❌ 개인 세션 메시지 저장 실패: session=%s, ai=%s, error=%s", session_id, request.ai_instance_id, error, exc_info=(type(error), error, error.__traceback__))
        try:
            phase_started = time.perf_counter()
            await owner.db.rollback()
            rollback_ms = (time.perf_counter() - phase_started) * 1000
        except Exception as rollback_exc:
            log.debug("[ConversationService] rollback after personal persistence failure skipped: %s", rollback_exc)
        if isinstance(error, PersonalTerminalCommitUnresolved):
            raise error
        phase_started = time.perf_counter()
        await owner._persist_personal_session_failsafe(session_id=session_id, request=request, full_ai_response=full_ai_response, response_metadata=response_metadata, override_cognitive_segments=override_cognitive_segments, processing_time_ms=processing_time_ms, interrupt_reason=interrupt_reason, error=error)
        failsafe_ms = (time.perf_counter() - phase_started) * 1000
        return bool(getattr(owner, "_terminal_persisted", False))
    except Exception as exc:
        status, error_type = "error", type(exc).__name__
        raise
    finally:
        _emit_personal_persistence_timing(
            status=status, session_id=session_id, request=request, persistable_processors=persistable_processors,
            is_interrupted=is_interrupted, interrupt_reason=interrupt_reason, owner=owner, commit_ms=commit_ms,
            rollback_ms=rollback_ms, failsafe_ms=failsafe_ms, total_started=total_started, error_type=error_type,
            timings=timings,
        )


def _has_provider_reasoning_parts(content: UniversalContent | str | None) -> bool:
    for part in to_content_parts(content):
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type in _PROVIDER_REASONING_PART_TYPES:
            return True
    return False


def _decode_notify_ack_text(value: str) -> Any:
    text = value.strip()
    if not text or text[0] not in "[{":
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None


def _is_notify_registration_ack_output(value: Any) -> bool:
    """Return true for notify registration receipts that are not assistant answers."""
    if isinstance(value, str):
        decoded = _decode_notify_ack_text(value)
        return _is_notify_registration_ack_output(decoded) if decoded is not None else False
    if isinstance(value, dict):
        status = value.get("status")
        event_type = value.get("event_type")
        if (
            event_type == "delegate_registered"
            or status == "auto_wake_registered"
            or status == "delegate_registered"
        ):
            return True
        for key in ("content", "text", "output", "result", "message"):
            candidate = value.get(key)
            if candidate not in (None, "", []):
                if _is_notify_registration_ack_output(candidate):
                    return True
        return False
    if isinstance(value, list):
        return any(_is_notify_registration_ack_output(item) for item in value)
    return False

def _canonical_turn_transcript_is_notify_ack_only(value: Any) -> bool:
    if not isinstance(value, list) or not value:
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        role = str(item.get("role") or "").strip().lower()
        if role != "assistant":
            return False
        if item.get("tool_calls") not in (None, [], ""):
            return False
        if not _is_notify_registration_ack_output(item.get("content")):
            return False
    return True


def _resolve_terminal_assistant_outputs(
    *,
    terminal_proc: dict[str, Any],
    is_last_terminal: bool,
    full_ai_response: UniversalContent,
    runtime_canonical_turn_transcript: Any,
    is_interrupted: bool,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
) -> tuple[UniversalContent | str | None, UniversalContent | str | None]:
    assistant_output = terminal_proc.get("output")
    if _is_notify_registration_ack_output(assistant_output):
        assistant_output = None
    full_response_candidate = None if _is_notify_registration_ack_output(full_ai_response) else full_ai_response
    transcript_assistant_output = assistant_output
    if is_last_terminal and _has_provider_reasoning_parts(full_response_candidate):
        transcript_assistant_output = full_response_candidate
    if is_last_terminal and (not has_visible_content(assistant_output)) and has_visible_content(full_response_candidate):
        assistant_output = full_response_candidate
        transcript_assistant_output = full_response_candidate
    if is_last_terminal and not has_visible_content(assistant_output):
        transcript_output = resolve_terminal_final_response_from_canonical_turn_transcript(
            canonical_turn_transcript=(
                runtime_canonical_turn_transcript
                if isinstance(runtime_canonical_turn_transcript, list)
                else None
            ),
        )
        if _is_notify_registration_ack_output(transcript_output):
            transcript_output = None
        if has_visible_content(transcript_output):
            assistant_output = transcript_output
    if is_last_terminal and is_interrupted and (not has_visible_content(assistant_output)):
        assistant_output = "[응답이 중단되었습니다]"
    if not has_visible_content(transcript_assistant_output):
        transcript_assistant_output = assistant_output
    return assistant_output, transcript_assistant_output


class PersonalTerminalCommitUnresolved(RuntimeError):
    """Do not publish a markerless final answer after T1 could not be verified."""

async def _commit_terminal_projection_transition(
    *,
    owner: Any,
    request: Any,
    session_id: UUID,
    terminal_receipt: dict[str, Any],
) -> None:
    execution_id = str(getattr(owner, "_current_execution_id", None) or "").strip()
    if not execution_id:
        raise ValueError("Personal terminal projection requires an execution identity")
    turn_id = str(getattr(owner, "_current_turn_id", None) or "").strip() or None
    fresh_unit_of_work = getattr(owner, "unit_of_work", None)
    if fresh_unit_of_work is None:
        fresh_unit_of_work = fresh_unit_of_work_from_session(owner.db)
    barrier_uow = ExistingSessionCommitUnitOfWork(
        owner.db,
        fresh_unit_of_work=fresh_unit_of_work,
    )
    try:
        receipt = await commit_terminal_projection_transition(
            execution_id=execution_id,
            session_id=session_id,
            user_id=getattr(owner, "_user_uuid", None),
            ai_instance_id=request.ai_instance_id,
            turn_id=turn_id,
            terminal_receipt=terminal_receipt,
            unit_of_work=barrier_uow,
            deliver_staged_results=True,
            commit_transition_fn=commit_transition,
        )
    except Exception as exc:
        # The barrier already attempted fresh read-back. Do not let the ordinary
        # projection failsafe create a final answer outside the same input cut.
        raise PersonalTerminalCommitUnresolved("Personal terminal commit could not be verified") from exc
    owner._terminal_transition_commit_owned = barrier_uow.commit_scope_entered
    runtime = _resolve_goal_publication_runtime(owner=owner, request=request)
    if runtime is not None:
        runtime.terminal_transition_receipt = transition_receipt_to_dict(receipt)


def _propagate_verified_terminal_projection_receipt(
    result: tuple[UUID | None, UUID | None],
    local_coverage_receipts: list[dict[str, Any]],
    projection_coverage_receipts: list[dict[str, Any]] | None,
) -> None:
    saved_id, _ = result
    if saved_id is None:
        if local_coverage_receipts:
            raise ValueError("Skipped personal terminal assistant upsert produced an unexpected coverage receipt")
        return
    if len(local_coverage_receipts) != 1:
        raise ValueError("Personal terminal assistant upsert must produce exactly one projection coverage receipt")
    coverage_receipt = local_coverage_receipts[0]
    require_verified_projection_coverage(
        coverage_receipt,
        require_persisted_rows=True,
    )
    if projection_coverage_receipts is not None:
        projection_coverage_receipts.append(clone_json_value(coverage_receipt))


def _resolve_single_terminal_persistence_payload(
    *,
    terminal_proc: dict[str, Any],
    is_last_terminal: bool,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    log: Any,
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]] | None,
    list[dict[str, Any]] | None,
    UniversalContent | str | None,
    list[dict[str, Any]] | None,
]:
    terminal_metadata = terminal_proc.get("metadata") or {}
    runtime_transcript = terminal_metadata.get("canonical_turn_transcript")
    if _canonical_turn_transcript_is_notify_ack_only(runtime_transcript):
        terminal_metadata = clone_json_value(terminal_metadata) if isinstance(terminal_metadata, dict) else {}
        terminal_metadata.pop("canonical_turn_transcript", None)
        runtime_transcript = None

    cognitive_segments = materialize_cognitive_segments_from_metadata(terminal_metadata)
    cognitive_segments = clone_json_value(cognitive_segments) if cognitive_segments else None
    if cognitive_segments is None and is_last_terminal and isinstance(override_cognitive_segments, list):
        cognitive_segments = clone_json_value(override_cognitive_segments)
    if cognitive_segments is None and is_last_terminal and isinstance(response_metadata, dict):
        response_segments = materialize_cognitive_segments_from_metadata(response_metadata)
        cognitive_segments = clone_json_value(response_segments) if response_segments else None

    tool_calls_for_db = extract_tool_calls_for_db(cognitive_segments=cognitive_segments)
    if tool_calls_for_db:
        log.debug("[ConversationService] Extracted %s tool_calls for DB", len(tool_calls_for_db))
    assistant_output, transcript_assistant_output = _resolve_terminal_assistant_outputs(
        terminal_proc=terminal_proc,
        is_last_terminal=is_last_terminal,
        full_ai_response=full_ai_response,
        runtime_canonical_turn_transcript=runtime_transcript,
        is_interrupted=is_interrupted,
        has_visible_content=has_visible_content,
    )
    canonical_turn_transcript = build_canonical_turn_transcript(
        assistant_output=transcript_assistant_output,
        cognitive_segments=cognitive_segments,
        existing_canonical_turn_transcript=runtime_transcript if isinstance(runtime_transcript, list) else None,
    ) or None
    return terminal_metadata, cognitive_segments, tool_calls_for_db, assistant_output, canonical_turn_transcript


def _resolve_terminal_dedupe_anchor(
    *,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    terminal_dedupe_state: dict[str, Any],
) -> tuple[UUID | None, list[dict[str, Any]]]:
    normalized_transcript = normalize_canonical_turn_transcript(canonical_turn_transcript)
    previous_transcript = terminal_dedupe_state.get("canonical_turn_transcript")
    previous_message_id = terminal_dedupe_state.get("message_id")
    if normalized_transcript and normalized_transcript == previous_transcript and isinstance(previous_message_id, UUID):
        return previous_message_id, normalized_transcript
    return None, normalized_transcript


async def _save_single_terminal_processor(
    *,
    repo: MessageRepository,
    terminal_proc: dict[str, Any],
    terminal_index: int,
    is_last_terminal: bool,
    session_id: UUID,
    ai_instance_id: UUID,
    ai_instance_name: str,
    full_ai_response: UniversalContent,
    processing_time_ms: int,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    is_interrupted: bool,
    interrupt_reason: str | None,
    has_visible_content: Callable[[UniversalContent | str | None], bool],
    user_uuid: UUID | None,
    current_assistant_message_id: UUID | None,
    projection_coverage_receipts: list[dict[str, Any]] | None,
    terminal_dedupe_state: dict[str, Any],
    log: Any,
) -> tuple[UUID | None, UUID | None]:
    """단일 터미널 프로세서의 assistant 메시지를 저장한다."""
    processor_snapshot = clone_json_value(terminal_proc)
    terminal_metadata, cognitive_segments, tool_calls_for_db, assistant_output, canonical_turn_transcript = (
        _resolve_single_terminal_persistence_payload(
            terminal_proc=terminal_proc,
            is_last_terminal=is_last_terminal,
            full_ai_response=full_ai_response,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted,
            has_visible_content=has_visible_content,
            log=log,
        )
    )
    per_processor_metadata = build_persistable_processor_metadata(
        terminal_proc=terminal_proc,
        terminal_metadata=terminal_metadata,
        processor_snapshot=processor_snapshot,
        ai_instance_name=ai_instance_name,
        processing_time_ms=processing_time_ms,
        cognitive_segments=cognitive_segments,
        response_metadata=response_metadata,
        is_interrupted=is_interrupted,
        interrupt_reason=interrupt_reason,
        is_last_terminal=is_last_terminal,
        canonical_turn_transcript=canonical_turn_transcript,
        log=log,
    )
    message_id_override, normalized_transcript = _resolve_terminal_dedupe_anchor(
        canonical_turn_transcript=canonical_turn_transcript,
        terminal_dedupe_state=terminal_dedupe_state,
    )
    local_coverage_receipts: list[dict[str, Any]] = []
    result = await upsert_personal_terminal_assistant_message(
        repo=repo,
        terminal_index=terminal_index,
        session_id=session_id,
        user_uuid=user_uuid,
        ai_instance_id=ai_instance_id,
        assistant_output=assistant_output,
        processor_snapshot=processor_snapshot,
        tool_calls_for_db=None if canonical_turn_transcript else tool_calls_for_db if tool_calls_for_db else None,
        response_metadata=per_processor_metadata,
        canonical_turn_transcript=canonical_turn_transcript,
        processing_time_ms=processing_time_ms,
        current_assistant_message_id=current_assistant_message_id,
        message_id_override=message_id_override,
        projection_coverage_receipts=local_coverage_receipts,
    )
    _propagate_verified_terminal_projection_receipt(result, local_coverage_receipts, projection_coverage_receipts)
    saved_id, _ = result
    if saved_id is not None:
        terminal_dedupe_state["message_id"] = saved_id
        terminal_dedupe_state["canonical_turn_transcript"] = normalized_transcript
    return result


__all__ = [
    "handle_personal_session_response",
    "persist_personal_terminal_processors",
]
