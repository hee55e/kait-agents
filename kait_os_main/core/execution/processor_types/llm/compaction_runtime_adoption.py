"""Runtime-to-durable compaction adoption and validated boundary reconciliation.

Shared by pre-call, provider-overflow and hybrid paths. Owns isolated current-turn
snapshots, the DTT participant/cutoff assembly, freshness retries and local boundary
rejoin. Summary generation, mode/retry orchestration, DB phase lifetime and event
yields stay with their callers. The existing compaction and turn-persistence owners
retain durable validation and row-writing authority.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from uuid import UUID
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError

from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
from kait_os_main.core.common.session_compaction_candidate import (
    build_compaction_source_message_digests, build_compaction_source_prompt_digest,
)
from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_runtime import (
    OccurrenceStamp,
    can_apply_occurrence_stamps,
    close_retained_projection,
    extract_history_order_from_prompt_message,
    prepare_persisted_occurrence_stamps,
    propagate_committed_span,
    propagate_projection_end,
    stamp_persisted_occurrence_identity,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    build_compaction_summary_content_parts,
    has_compaction_summary_boundary,
)
from kait_os_main.core.execution.durable_transition_contract import (
    DurableTransitionConflict, DurableTransitionReceipt, DurableTransitionVerificationRequired,
)
from kait_os_main.core.execution.processor_types.llm.compaction import (
    COMPACTION_ADOPTION_TRANSITION_KIND,
    CompactionAdoptionError,
    commit_compaction_summary_adoption,
)
from kait_os_main.core.execution.processor_types.llm.compaction_projection_receipts import ProjectionReceipt
from kait_os_main.core.execution.processor_types.llm import compaction_turn_persistence as turn_persistence
from kait_os_main.core.orchestration.dependencies import OrchestrationUnitOfWorkPort
from kait_os_main.core.runtime.service_ports import record_board_compaction_handoffs_best_effort
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_owned_snapshot

logger = logging.getLogger(f"{__package__}.execution_pipeline")
_ADOPTION_RETRY_LIMIT = 2


@dataclass(slots=True)
class PrevalidatedBridge:
    """One detached marker and its exact source; only validated adoption supplies stamps."""

    snapshot_id: str
    boundary_index: int
    boundary: Message
    source_digests: tuple[str, ...]
    stamps: tuple[OccurrenceStamp, ...] = ()


@dataclass(frozen=True)
class AdoptionRequest:
    """Borrowed inputs, not snapshots. Resolve UoW and clone buffers per attempt.

    The sole capability is a late UoW reader, preserving runtime replacement
    across a freshness retry. No processor or pipeline object crosses this API.
    """

    read_unit_of_work: Callable[[], OrchestrationUnitOfWorkPort | None]
    session_uuid: UUID | str | None
    ai_instance_uuid: UUID | str | None
    summary_user_id: UUID | str | None
    auto_compaction: object
    current_turn_messages: list[Message] | None
    current_turn_source_messages: list[Message] | None
    execution_id: UUID | str | None
    turn_id: UUID | str | None
    persisted_current_turn_messages: list[Message] | None = None
    persisted_current_turn_source_messages: list[Message] | None = None
    live_messages: list[Message] | None = None
    source: str = "session_compaction"
    bridge: PrevalidatedBridge | None = None
    # A detached payload without its original owners cannot acknowledge live output.
    persisted_current_turn_owners: tuple[Message, ...] = field(default=(), kw_only=True, repr=False, compare=False)


def _clone_compaction_message(message: Message) -> Message:
    """Clone one runtime message through an isolation-enforcing snapshot."""
    memo: dict[int, object] = {}
    clone = Message(
        role=message.role,
        content=clone_owned_snapshot(
            message.content,
            memo=memo,
            path="message.content",
        ),
        tool_calls=(
            clone_owned_snapshot(
                message.tool_calls,
                memo=memo,
                path="message.tool_calls",
            )
            if message.tool_calls is not None
            else None
        ),
        tool_call_id=message.tool_call_id,
        name=message.name,
        metadata=(
            clone_owned_snapshot(
                message.metadata,
                memo=memo,
                path="message.metadata",
            )
            if message.metadata is not None
            else None
        ),
        is_error=message.is_error,
        tools=(
            clone_owned_snapshot(
                message.tools,
                memo=memo,
                path="message.tools",
            )
            if message.tools is not None
            else None
        ),
    )
    propagate_committed_span(message, clone)
    propagate_projection_end(message, clone)
    if hasattr(message, "_pin_input"):
        clone._pin_input = message._pin_input
    if hasattr(message, "_pin_suffix"):
        clone._pin_suffix = clone_owned_snapshot(message._pin_suffix, memo=memo, path="message.pin_suffix")
    return propagate_runtime_owned_session_compaction_summary_provenance(
        message,
        clone,
    )


def _clone_compaction_messages(messages: Sequence[Message]) -> list[Message]:
    """Snapshot a compaction message list without generic object-graph copying."""
    return [_clone_compaction_message(message) for message in messages]


def snapshot_current_turn(messages: list[Message] | None) -> tuple[list[Message], tuple[Message, ...]]:
    """Bind a persistence copy to the exact outputs it can acknowledge, before any await or retry."""
    owners = tuple(messages or ())
    return _clone_compaction_messages(owners), owners


def _restore_compaction_messages(
    messages: list[Message],
    snapshot: list[Message] | None,
) -> None:
    if snapshot is None:
        return
    messages.clear()
    messages.extend(_clone_compaction_messages(snapshot))


def _rejoin_validated_compaction_boundary(
    *,
    messages: list[Message],
    source_messages: list[Message],
    auto_compaction: object,
    expected_canonical_digest: str,
    expected_bridge_source_digest: str,
    materialize: bool = True,
) -> tuple[str, int, Message]:
    """Validate one clone boundary against exact canonical and bridge sources.

    Validate the original and budgeted sources before DTT. A detached rejoin
    also checks the unmodified prefix immediately before local publication.
    """

    if build_compaction_source_prompt_digest(messages) != expected_canonical_digest:
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin canonical source digest diverged"
        )
    if len(source_messages) != len(messages) + 1:
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin requires exactly one synthetic boundary"
        )
    snapshot_id = str(getattr(auto_compaction, "snapshot_id", "") or "").strip()
    if not snapshot_id:
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin requires a non-empty snapshot identity"
        )

    boundary_indexes: list[int] = []
    for index, message in enumerate(source_messages):
        if not has_compaction_summary_boundary(
            metadata=getattr(message, "metadata", None),
            content=getattr(message, "content", None),
        ):
            continue
        candidate_snapshot_id = str(
            extract_session_compaction_snapshot_id(getattr(message, "metadata", None))
            or ""
        ).strip()
        if candidate_snapshot_id == snapshot_id:
            boundary_indexes.append(index)
    if len(boundary_indexes) != 1:
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin requires one matching summary boundary"
        )

    boundary_index = boundary_indexes[0]
    source_without_boundary = [
        message
        for index, message in enumerate(source_messages)
        if index != boundary_index
    ]
    if len(source_without_boundary) != len(messages):
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin source cardinality diverged"
        )
    if (
        build_compaction_source_prompt_digest(source_without_boundary)
        != expected_bridge_source_digest
    ):
        raise DurableTransitionVerificationRequired(
            "compaction bridge rejoin source content or metadata diverged"
        )

    boundary = _clone_compaction_message(source_messages[boundary_index])
    if materialize:
        messages.insert(boundary_index, boundary)
    return snapshot_id, boundary_index, boundary


def prevalidate_bridge(
    *, messages: list[Message], source_messages: list[Message], auto_compaction: object,
    expected_canonical_digest: str | None, expected_bridge_source_digest: str | None,
) -> PrevalidatedBridge:
    if expected_canonical_digest is None or expected_bridge_source_digest is None:
        raise DurableTransitionVerificationRequired("compaction bridge source digests are unavailable")
    snapshot_id, index, boundary = _rejoin_validated_compaction_boundary(
        messages=messages, source_messages=source_messages, auto_compaction=auto_compaction,
        expected_canonical_digest=expected_canonical_digest,
        expected_bridge_source_digest=expected_bridge_source_digest, materialize=False,
    )
    return PrevalidatedBridge(snapshot_id, index, boundary, build_compaction_source_message_digests(messages))


def rejoin_or_defer(
    *, messages: list[Message], bridge: PrevalidatedBridge, recovery_state: dict[str, object] | None,
) -> bool:
    if _materialize_prevalidated_compaction_boundary(
        messages=messages, boundary=bridge.boundary, boundary_index=bridge.boundary_index,
        expected_source_message_digests=bridge.source_digests, stamps=bridge.stamps,
    ):
        return True
    _queue_pending_compaction_boundary_rejoin(
        recovery_state=recovery_state, boundary=bridge.boundary, boundary_index=bridge.boundary_index,
        snapshot_id=bridge.snapshot_id, expected_source_message_digests=bridge.source_digests,
        stamps=bridge.stamps,
    )
    return False


def _materialize_prevalidated_compaction_boundary(
    *,
    messages: list[Message],
    boundary: Message,
    boundary_index: int,
    expected_source_message_digests: tuple[str, ...],
    stamps: tuple[OccurrenceStamp, ...] = (),
) -> bool:
    """Check the original prefix *before* writing durable row identities to it."""
    size = len(expected_source_message_digests)
    if type(boundary_index) is not int or not 0 <= boundary_index <= size <= len(messages):
        return False
    snapshot = extract_session_compaction_snapshot_id(boundary.metadata)
    if (
        not snapshot or boundary.role != "user"
        or not has_compaction_summary_boundary(metadata=boundary.metadata, content=boundary.content)
        or any(has_runtime_owned_session_compaction_summary_provenance(m)
               and extract_session_compaction_snapshot_id(m.metadata) == snapshot for m in messages)
        or build_compaction_source_message_digests(messages[:size]) != expected_source_message_digests
        or not can_apply_occurrence_stamps(
            messages, stamps, source_digests=expected_source_message_digests, boundary_index=boundary_index,
        )
    ):
        return False
    marker = _clone_compaction_message(boundary)
    # No await or external call between proof and publication. A tail appended
    # during persistence is outside the frozen source and never receives a stamp.
    for stamp in stamps:
        stamp.apply(messages)
    messages.insert(boundary_index, marker)
    # Deferred rejoin can resume provider work without a second restart event.
    # A concurrently appended suffix was never part of the previous projection.
    close_retained_projection(messages[:size + 1], snapshot_id=snapshot, boundary_index=boundary_index)
    return True


def _queue_pending_compaction_boundary_rejoin(
    *,
    recovery_state: dict[str, object] | None,
    boundary: Message,
    boundary_index: int,
    snapshot_id: str,
    expected_source_message_digests: tuple[str, ...],
    stamps: tuple[OccurrenceStamp, ...] = (),
) -> None:
    if not isinstance(recovery_state, dict):
        return
    recovery_state["pending_validated_boundary"] = {
        "boundary": _clone_compaction_message(boundary),
        "boundary_index": boundary_index,
        "snapshot_id": snapshot_id,
        "source_message_digests": tuple(expected_source_message_digests),
        "occurrence_stamps": stamps,
    }
    recovery_state["last_failure"] = "validated_adoption_rejoin_pending"


def _apply_pending_compaction_boundary_rejoin(
    *,
    messages: list[Message],
    recovery_state: dict[str, object] | None,
) -> tuple[str, int] | None:
    if not isinstance(recovery_state, dict):
        return None
    pending = recovery_state.get("pending_validated_boundary")
    if not isinstance(pending, dict):
        return None
    boundary = pending.get("boundary")
    source_digests = pending.get("source_message_digests")
    boundary_index = pending.get("boundary_index")
    snapshot_id = str(pending.get("snapshot_id") or "").strip()
    if (
        not isinstance(boundary, Message)
        or not isinstance(source_digests, tuple)
        or type(boundary_index) is not int
        or not snapshot_id
        or extract_session_compaction_snapshot_id(boundary.metadata) != snapshot_id
    ):
        return None
    if not _materialize_prevalidated_compaction_boundary(
        messages=messages,
        boundary=boundary,
        boundary_index=boundary_index,
        expected_source_message_digests=source_digests,
        stamps=pending.get("occurrence_stamps", ()),
    ):
        return None
    recovery_state.pop("pending_validated_boundary", None)
    recovery_state["last_failure"] = None
    return snapshot_id, boundary_index


def _project_finalized_cutoff(
    messages: list[Message], *, snapshot_id: str, provisional: int, finalized: int,
    expected_content: list[dict[str, str]],
) -> None:
    """Advance only the exact runtime boundary that the verified adoption covers."""
    if not snapshot_id or type(provisional) is not int or type(finalized) is not int or not 0 <= provisional < finalized:
        return
    candidates = [
        message for message in messages
        if has_runtime_owned_session_compaction_summary_provenance(message)
        and extract_session_compaction_snapshot_id(message.metadata) == snapshot_id
    ]
    if len(candidates) != 1:
        return
    boundary = candidates[0]
    metadata = boundary.metadata
    if (
        boundary.role != "user"
        or not isinstance(metadata, dict)
        or type(metadata.get("session_compaction_cutoff_order")) is not int
        or metadata["session_compaction_cutoff_order"] != provisional
        or boundary.content != expected_content
        or not has_compaction_summary_boundary(metadata=metadata, content=boundary.content)
    ):
        return
    # Metadata can be shared with an isolated pre-adoption view. Never mutate it in place.
    boundary.metadata = {**metadata, "session_compaction_cutoff_order": finalized}


async def commit(*, request: AdoptionRequest) -> DurableTransitionReceipt:
    session_uuid = request.session_uuid
    ai_instance_uuid = request.ai_instance_uuid
    summary_user_id = request.summary_user_id
    auto_compaction = request.auto_compaction
    current_turn_messages = request.current_turn_messages
    current_turn_source_messages = request.current_turn_source_messages
    execution_id = request.execution_id
    turn_id = request.turn_id
    persisted_current_turn_messages = request.persisted_current_turn_messages
    persisted_current_turn_source_messages = request.persisted_current_turn_source_messages
    live_messages = request.live_messages
    source = request.source
    unit_of_work = request.read_unit_of_work()
    if persisted_current_turn_messages is None:
        copied_current_turn_messages, owners = snapshot_current_turn(current_turn_messages)
    else:
        copied_current_turn_messages = _clone_compaction_messages(persisted_current_turn_messages)
        owners = request.persisted_current_turn_owners
    # The writer empties its private list; keep its values for the acknowledgement.
    buffered = tuple(copied_current_turn_messages)
    persisted_this_attempt = False
    copied_source_messages = _clone_compaction_messages(
        persisted_current_turn_source_messages
        if persisted_current_turn_source_messages is not None
        else (current_turn_source_messages or [])
    )
    bridge = request.bridge
    snapshot_id = str(getattr(auto_compaction, "snapshot_id", "") or "").strip()
    if bridge is not None and (
        live_messages is None or bridge.snapshot_id != snapshot_id
        or extract_session_compaction_snapshot_id(bridge.boundary.metadata) != snapshot_id
        or build_compaction_source_message_digests(copied_source_messages) != bridge.source_digests
    ):
        raise DurableTransitionVerificationRequired("compaction bridge persistence source diverged")
    projection_coverage_receipts: list[ProjectionReceipt] = []
    provisional_cutoff = int(getattr(auto_compaction, "cutoff_message_order", 0) or 0)
    summarized_source_messages = _clone_compaction_messages(
        list(getattr(auto_compaction, "summarized_source_messages", ()) or ())
    )
    requires_cutoff_finalization = any(
        extract_history_order_from_prompt_message(message) is None
        for message in summarized_source_messages
    )
    finalized_cutoff: int | None = None

    async def _persist_copied_current_turn(commit_db: object) -> None:
        nonlocal persisted_this_attempt
        if requires_cutoff_finalization:
            projection_coverage_receipts.extend(
                await turn_persistence._load_prior_verified_compaction_projection_receipts(
                    db_session=commit_db,
                    execution_id=execution_id,
                    turn_id=turn_id,
                    provisional_cutoff=provisional_cutoff,
                    summarized_source_messages=summarized_source_messages,
                )
            )
        await turn_persistence._persist_current_turn_messages_before_compaction(
            db_session=commit_db,
            session_uuid=session_uuid,
            ai_instance_uuid=ai_instance_uuid,
            user_uuid=summary_user_id,
            current_turn_messages=copied_current_turn_messages,
            current_turn_source_messages=copied_source_messages,
            execution_id=execution_id,
            turn_id=turn_id,
            projection_coverage_receipts=projection_coverage_receipts,
        )
        # An idempotent replay returns the committed receipt without running
        # this writer; its acknowledgement cannot cover unpersisted output.
        persisted_this_attempt = True

    def _resolve_finalized_cutoff() -> int:
        nonlocal finalized_cutoff
        finalized_cutoff = turn_persistence._resolve_verified_compaction_cutoff(
            provisional_cutoff=provisional_cutoff,
            summarized_source_messages=summarized_source_messages,
            projection_coverage_receipts=projection_coverage_receipts,
        )
        return finalized_cutoff

    summary_text = str(getattr(auto_compaction, "summary_text", "") or "").strip()
    original_user_prompt = str(getattr(auto_compaction, "original_user_prompt", "") or "").strip() or None
    origin_request = getattr(auto_compaction, "origin_request", None)
    preserved_state = getattr(auto_compaction, "preserved_state", None)
    expected_content = (
        build_compaction_summary_content_parts(
            summary_text, original_user_prompt=original_user_prompt,
            origin_request=origin_request, preserved_state=preserved_state,
        )
        if requires_cutoff_finalization and live_messages is not None else None
    )
    receipt = await commit_compaction_summary_adoption(
        unit_of_work=unit_of_work,
        execution_id=execution_id,
        session_id=session_uuid,
        ai_instance_id=ai_instance_uuid,
        user_id=summary_user_id,
        turn_id=turn_id,
        source=source,
        summary_text=summary_text,
        original_user_prompt=original_user_prompt,
        origin_request=origin_request,
        preserved_state=preserved_state,
        snapshot_id=snapshot_id,
        cutoff_message_order=getattr(auto_compaction, "cutoff_message_order", None),
        mode=str(getattr(auto_compaction, "mode", "") or ""),
        trigger_reason=getattr(auto_compaction, "trigger_reason", None),
        created_at=getattr(auto_compaction, "created_at", None),
        active_prompt_compaction_count=getattr(
            auto_compaction,
            "active_prompt_compaction_count",
            None,
        ),
        generation_diagnostics=getattr(
            auto_compaction,
            "generation_diagnostics",
            None,
        ),
        pre_append_callback=_persist_copied_current_turn,
        finalized_cutoff_resolver=(
            _resolve_finalized_cutoff if requires_cutoff_finalization else None
        ),
    )
    if receipt is None:
        raise DurableTransitionVerificationRequired("compaction adoption returned no validated durable receipt")
    # Buffered and live messages may alias. Compare before our own stamps,
    # but consume only after every required local write has succeeded.
    consume = (
        persisted_this_attempt
        and isinstance(current_turn_messages, list) and bool(buffered)
        and len(current_turn_messages) >= len(buffered) == len(owners)
        and all(current_turn_messages[i] is owner and owner == buffered[i] for i, owner in enumerate(owners))
    )
    if finalized_cutoff is not None:
        if (
            not isinstance(receipt, DurableTransitionReceipt)
            or receipt.transition_kind != COMPACTION_ADOPTION_TRANSITION_KIND
            or receipt.transition_id != snapshot_id
        ):
            raise DurableTransitionVerificationRequired("compaction cutoff has no matching adoption receipt")
        if live_messages is not None and expected_content is not None:
            _project_finalized_cutoff(
                [bridge.boundary] if bridge is not None else live_messages,
                snapshot_id=snapshot_id, provisional=provisional_cutoff,
                finalized=finalized_cutoff, expected_content=expected_content,
            )
        try:
            setattr(auto_compaction, "cutoff_message_order", finalized_cutoff)
            setattr(auto_compaction, "summarized_source_messages", ())
        except Exception:
            logger.debug(
                "[LLMExecutionPipelineService] Finalized compaction cutoff could not be reflected into the transient result object.",
                exc_info=True,
            )
    if bridge is not None:
        # Never derive the deferred write set from a possibly changed live list.
        # A pending rejoin retains only compact proofs, not the transcripts.
        bridge.stamps = prepare_persisted_occurrence_stamps(copied_source_messages, projection_coverage_receipts)
    elif live_messages is not None:
        # The committed receipts are the only proof that these live rows now exist
        # durably. Writing the identity back keeps the prompt coherent with storage,
        # so the next compaction in this turn reads the order instead of re-proving it.
        stamped_count = stamp_persisted_occurrence_identity(
            live_messages,
            projection_coverage_receipts,
        )
        if stamped_count:
            logger.info(
                "[LLMExecutionPipelineService] Stamped %s live prompt message(s) with verified durable identity after compaction adoption (source=%s).",
                stamped_count,
                source,
            )
    if consume and current_turn_messages is not None:
        del current_turn_messages[:len(buffered)]

    board_descriptors = getattr(auto_compaction, "board_projection_descriptors", ())
    if board_descriptors:
        try:
            async with unit_of_work.open("processor.compaction_board_handoff") as board_db:
                await record_board_compaction_handoffs_best_effort(
                    db_session=board_db,
                    user_id=summary_user_id,
                    session_id=session_uuid,
                    snapshot_id=str(getattr(auto_compaction, "snapshot_id", "") or ""),
                    descriptors=board_descriptors,
                )
        except Exception:
            logger.exception(
                "[LLMExecutionPipelineService] Board compaction handoff failed after validated adoption; retaining the durable compaction boundary."
            )
    return receipt


async def commit_with_retry(
    *, request: AdoptionRequest, recovery_state: dict[str, object] | None,
) -> DurableTransitionReceipt:
    """Retry fresh-tail races, then fail closed without replaying the summary."""

    state = recovery_state if isinstance(recovery_state, dict) else None
    attempt = 0
    while True:
        try:
            receipt = await commit(request=request)
            if receipt is None:
                raise DurableTransitionVerificationRequired(
                    "compaction adoption returned no validated durable receipt"
                )
            if state is not None:
                state["adoption_retries"] = attempt
                state["last_failure"] = None
            return receipt
        except DurableTransitionVerificationRequired as exc:
            normalized = str(exc).strip().lower()
            retryable = any(
                marker in normalized
                for marker in (
                    "fresh validation",
                    "expected predecessor",
                    "exact tail",
                    "stale",
                )
            )
            if retryable and attempt < _ADOPTION_RETRY_LIMIT:
                attempt += 1
                if state is not None:
                    state["adoption_retries"] = attempt
                    state["last_failure"] = "durable_adoption_freshness_race"
                await asyncio.sleep(0)
                continue
            failure_reason = (
                "durable_adoption_retry_exhausted"
                if retryable
                else "durable_adoption_verification_required"
            )
            if state is not None:
                state["adoption_retries"] = attempt
                state["last_failure"] = failure_reason
                state["last_adoption_error"] = type(exc).__name__
            raise CompactionAdoptionError(
                failure_reason,
                cause=exc,
                adoption_retries=attempt,
            ) from exc
        except DurableTransitionConflict as exc:
            failure_reason = "durable_adoption_conflict"
            if state is not None:
                state["adoption_retries"] = attempt
                state["last_failure"] = failure_reason
                state["last_adoption_error"] = type(exc).__name__
            raise CompactionAdoptionError(
                failure_reason,
                cause=exc,
                adoption_retries=attempt,
            ) from exc
        except CompactionAdoptionError:
            raise
        except Exception as exc:
            failure_reason = "durable_adoption_persistence_failed"
            if state is not None:
                state["adoption_retries"] = attempt
                state["last_failure"] = failure_reason
                state["last_adoption_error"] = type(exc).__name__
            raise CompactionAdoptionError(
                failure_reason,
                cause=exc,
                adoption_retries=attempt,
            ) from exc


_SUMMARY_RECOVERABLE_REENTRY_REASONS = frozenset({"compaction_summary_capacity_exhausted"})


def _coerce_compaction_adoption_error(
    error: Exception,
    *,
    stage: str,
    recovery_state: dict[str, object] | None = None,
) -> CompactionAdoptionError:
    if isinstance(error, CompactionAdoptionError):
        return error
    if isinstance(error, DurableTransitionVerificationRequired):
        reason = "durable_adoption_verification_required"
    elif isinstance(error, DurableTransitionConflict):
        reason = "durable_adoption_conflict"
    else:
        reason = "durable_adoption_persistence_failed"
    state = recovery_state if isinstance(recovery_state, dict) else None
    adoption_retries = (
        max(int(state.get("adoption_retries", 0) or 0), 0)
        if state is not None
        else 0
    )
    if state is not None:
        state["last_failure"] = reason
        state["last_adoption_error"] = type(error).__name__
    return CompactionAdoptionError(
        reason,
        cause=error,
        adoption_retries=adoption_retries,
        diagnostic={"stage": str(stage or "compaction_adoption")},
    )


def _summary_failure_requires_causal_propagation(
    error: CompactionSummaryGenerationError,
) -> bool:
    return str(getattr(error, "reason", "") or "").strip() not in (
        _SUMMARY_RECOVERABLE_REENTRY_REASONS
    )


def _record_compaction_operational_reentry(
    *,
    recovery_state: dict[str, object] | None,
    phase: str,
    error: Exception | None = None,
) -> int:
    state = recovery_state if isinstance(recovery_state, dict) else None
    normalized_phase = str(phase or "compaction_operational_reentry").strip()
    cycle_key = f"{normalized_phase}_cycles"
    cycle = int(state.get(cycle_key, 0) or 0) + 1 if state is not None else 1
    if state is not None:
        state[cycle_key] = cycle
        state["last_failure"] = normalized_phase
        if error is not None:
            state["last_operational_error"] = type(error).__name__
        else:
            state.pop("last_operational_error", None)
    return cycle


async def _resolve_compaction_summary_user_id(
    *,
    db_session: object,
    session_uuid: object,
) -> object | None:
    if db_session is None or session_uuid is None:
        return None

    try:
        from kait_os_main.crud.chat import crud_chat_session

        session = await crud_chat_session.get_session(db_session, session_uuid)
        session_user_id = coerce_uuid(getattr(session, "user_id", None))
        if session_user_id is not None:
            return session_user_id
    except Exception as exc:
        logger.debug(
            "[LLMExecutionPipelineService] Failed to resolve compaction summary user_id from session owner: %s",
            exc,
        )
    return None
