"""One local, unsent first flight: verify a detached replacement before adoption.

Never a provider retry or a token bridge. The wire owner measures the replacement;
the compaction owner selects the closed prefix and persists the typed boundary.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.history_compaction import project_prompt_messages_for_model
from kait_os_main.core.common.session_compaction_candidate import (
    build_compaction_source_prompt_digest as digest, digest_compaction_candidate_value,
)
from kait_os_main.core.common.session_compaction_runtime import (
    extract_history_order_from_prompt_message, is_compaction_summary_prompt_message,
)
from kait_os_main.core.common.session_compaction_summary import (
    CompactionSummaryCapacityExhausted, CompactionSummaryGenerationError,
)
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.execution.processor_types.llm import (
    compaction_presentation as view, compaction_runtime_adoption as adoption,
    predictive_compaction, provider_prompt_projection as projection,
)
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError
from kait_os_main.core.llm_direct.stream_admission import RequestSize
from kait_os_main.schemas.message import Message
from .contracts import OverflowHistory
from .runtime import OverflowRuntime

logger = logging.getLogger(__name__)
TRIGGER = 'pre_call_request_bytes'
PENDING_FLIGHT = 'request_bytes_adopted_snapshot'


@dataclass(frozen=True, slots=True)
class ByteRecovery:
    original: RequestSize
    llm: object
    config: dict[str, object]
    sent_projection: list[Message]
    budget: int
    iteration: int
    processor_name: str
    session_id: str
    execution_id: object
    turn_id: object
    handler: object
    stage_emitter: object
    predictive_state: dict[str, object] | None
    measure: Callable[[list[Message]], Awaitable[RequestSize | None]]


def accept_result(state: dict[str, object], event: object) -> None:
    """Only a persisted, successful result unlocks another independent recovery.

    Both handlers publish their final tuple *after* saving it. The consumer
    may close the generator right there without requesting a StopAsyncIteration.
    """
    if (PENDING_FLIGHT in state and isinstance(event, tuple) and len(event) == 3
            and isinstance(event[0], Message) and event[0].role == 'assistant'
            and not event[0].is_error and not (event[0].metadata or {}).get('stream_error')):
        state.pop(PENDING_FLIGHT)


def _pins(messages: list[Message]) -> str:
    # The canonical DTT digest intentionally excludes transient prompt suffixes.
    return digest_compaction_candidate_value([getattr(m, '_pin_suffix', None) for m in messages])


def _fits(original: RequestSize, proposed: RequestSize | None) -> bool:
    return (proposed is not None and proposed.limit == original.limit
            and proposed.actual <= original.limit < original.actual)


def _status(request: ByteRecovery, status: str, *, stage: str | None = None,
            chars: int = 0, seq: int = 0, error: str | None = None) -> str:
    return view._build_session_compaction_status_event(
        status=status, phase='summarizing' if stage else 'compaction', mode='compaction',
        iteration=request.iteration, processor_name=request.processor_name, trigger_reason=TRIGGER,
        prompt_budget=request.budget, summary_stage=stage, summary_chars=chars, progress_seq=seq, error=error,
    )


async def _recover(
    request: ByteRecovery, history: OverflowHistory, runtime: OverflowRuntime,
    progress: Callable[[str, int], Awaitable[None]],
) -> list[object]:
    from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

    session, ai = runtime.read_identity(request.session_id)
    execution, turn = coerce_uuid(request.execution_id), coerce_uuid(request.turn_id)
    if (not session or not ai or not execution or not turn or coerce_uuid(request.session_id) != session
            or runtime.read_identity(None) not in ((session, ai), (None, ai)) or not runtime.read_uow()
            or type(request.budget) is not int or request.budget <= 0):
        return []
    state, canonical, buffer = history.recovery_state, history.canonical, history.current_turn
    if PENDING_FLIGHT in state or not isinstance(buffer, list):
        return []
    source = adoption._clone_compaction_messages(canonical)
    frozen_buffer, buffer_owners = adoption.snapshot_current_turn(buffer)
    original_digest, buffer_digest, pins = digest(source), digest(frozen_buffer), _pins(source)
    working = adoption._clone_compaction_messages(source)
    before = project_prompt_messages_for_model(working)
    if len(before) != len(working) or any(a is not b for a, b in zip(before, working)):
        return []  # never infer a boundary from a repaired or ambiguous source
    offset = int(bool(before) and before[0].role == 'system')
    service = SessionCompactionManager()
    ceiling = service._request_byte_summary_window(before[offset:])
    if not ceiling or not any(m.role in ('assistant', 'tool') for m in ceiling):
        return []
    # Even the maximal legal cut must leave the entire active suffix intact.
    # Do not spend a summary request when that suffix already fails on its own.
    mandatory = before[:offset] + before[offset + len(ceiling):]
    protected = await projection._build_provider_call_messages(messages=mandatory, processor_config=dict(request.config))
    if not _fits(request.original, await request.measure(protected)):
        return []
    async with runtime.open_db_phase('processor.compaction_preflight', policy='processor_required_open') as lease:
        if lease.db_session is None:
            return []
        user = await adoption._resolve_compaction_summary_user_id(db_session=lease.db_session, session_uuid=session)
        if not coerce_uuid(user):
            return []
        planning = await service._load_runtime_planning_state(db_session=lease.db_session, user_id=user, session_id=session)
    service.summary_progress = progress
    await progress('preparing', 0)
    result = await service.try_auto_compact_prompt_overflow(
        session_id=session, ai_instance_id=ai, messages=working, processor_config=dict(request.config),
        preferred_llm=request.llm, provider_limit=request.budget, prompt_budget=request.budget,
        trigger_reason=TRIGGER, compaction_gate='request_bytes', user_id=user, runtime_planning_state=planning,
    )
    if result is None or not result.summary_text.strip():
        return []
    consumed = result.summarized_source_messages
    if (not consumed or len(consumed) > len(ceiling) or any(a is not b for a, b in zip(consumed, ceiling))
            or consumed[-1].role not in ('assistant', 'tool')
            or extract_history_order_from_prompt_message(consumed[-1]) != result.cutoff_message_order):
        return []
    after = project_prompt_messages_for_model(working)
    suffix = before[offset + len(consumed):]
    if (not suffix or len(after) != offset + 1 + len(suffix)
            or not is_compaction_summary_prompt_message(after[offset])
            or any(a is not b for a, b in zip(after[:offset] + after[offset + 1:], before[:offset] + suffix))):
        return []
    projected = await projection._build_provider_call_messages(messages=after, processor_config=dict(request.config))
    # Verify what the provider sees too: tool repair, snipping or asset resolution
    # may not buy space by dropping or substituting any retained observation.
    if (len(projected) != len(after) or not is_compaction_summary_prompt_message(projected[offset])
            or digest(projected[:offset]) != digest(request.sent_projection[:offset])
            or digest(projected[offset + 1:]) != digest(request.sent_projection[-len(suffix):])):
        return []
    size = await request.measure(projected)
    if (not _fits(request.original, size) or runtime.read_identity(request.session_id) != (session, ai)
            or len(buffer) != len(buffer_owners) or any(a is not b for a, b in zip(buffer, buffer_owners))
            or digest(buffer) != buffer_digest or _pins(canonical) != pins or _pins(before) != pins):
        return []
    bridge = adoption.prevalidate_bridge(
        messages=canonical, source_messages=working, auto_compaction=result,
        expected_canonical_digest=original_digest, expected_bridge_source_digest=original_digest,
    )
    if working[bridge.boundary_index] is not after[offset]:
        return []
    # The adoption owner snapshots these values for the writer and consumes
    # only the unchanged live prefix, before the bridge applies durable stamps.
    await adoption.commit_with_retry(
        recovery_state=state, request=adoption.AdoptionRequest(
            read_unit_of_work=runtime.read_uow, session_uuid=session, ai_instance_uuid=ai,
            summary_user_id=user, auto_compaction=result, execution_id=execution, turn_id=turn,
            current_turn_messages=buffer, persisted_current_turn_messages=frozen_buffer,
            persisted_current_turn_owners=buffer_owners, current_turn_source_messages=source,
            live_messages=canonical, source='session_compaction:pre_call', bridge=bridge,
        ),
    )
    state[PENDING_FLIGHT] = bridge.snapshot_id
    # No generation retry, rollback or restoration past this durable point.
    joined = adoption.rejoin_or_defer(messages=canonical, bridge=bridge, recovery_state=state)
    predictive_compaction.invalidate(request.predictive_state)
    if history.cache is not None:
        projection._invalidate_projection_state(history.cache)
    events = []
    try:
        view._reset_streaming_handler_compaction_boundary(request.handler)
        event = view._emit_turn_stage(request.stage_emitter, stage='pre_call_compaction',
            transition_reason=RuntimeTransitionReason.AUTOCOMPACT_APPLIED.value,
            details={'iteration': request.iteration, 'trigger_reason': TRIGGER})
        if event:
            events.append(event)
        async with runtime.open_db_phase('processor.compaction_live_event', policy='processor_required_open') as lease:
            if lease.db_session is not None:
                live = await view._build_live_compaction_summary_event(db_session=lease.db_session, session_uuid=session,
                                                                      ai_instance_uuid=ai, auto_compaction=result)
                if live is not None:
                    events.append(live)
    except Exception:
        logger.exception('Could not present the validated request-size boundary; retaining adoption')
    events.append(_status(request, 'completed'))
    events.append(view._build_compaction_boundary_restart_event(
        reason=TRIGGER if joined else 'validated_adoption_rejoin_pending',
        signature=(bridge.snapshot_id, bridge.boundary_index) if joined else None,
        recovery_phase='request_bytes' if joined else 'durable_boundary_rejoin',
    ))
    logger.info('[RequestBytes] verified replacement: %s -> %s bytes, limit=%s snapshot=%s joined=%s',
                request.original.actual, size.actual, size.limit, bridge.snapshot_id, joined)
    return events


async def recover(request: ByteRecovery, history: OverflowHistory, runtime: OverflowRuntime) -> AsyncIterator[object]:
    """Expose live summary progress; own and drain the single child on all exits."""
    updates: asyncio.Queue[str | None] = asyncio.Queue()
    sequence = 0

    async def progress(stage: str, characters: int = 0) -> None:
        nonlocal sequence
        sequence += 1
        updates.put_nowait(_status(request, 'running', stage=stage, chars=characters, seq=sequence))

    task = asyncio.create_task(_recover(request, history, runtime, progress))
    task.add_done_callback(lambda _: updates.put_nowait(None))
    try:
        while (event := await updates.get()) is not None:
            yield event
        try:
            result = await task
        except CompactionSummaryCapacityExhausted:
            result = []
        except (CompactionAdoptionError, CompactionSummaryGenerationError) as error:
            await runtime.rollback(context='request_bytes_adoption', error=error)
            yield _status(request, 'failed', error=error.reason)
            raise
        except Exception as error:
            if PENDING_FLIGHT in history.recovery_state:
                raise
            logger.warning('[RequestBytes] cannot validate a replacement (%s)', type(error).__name__, exc_info=True)
            await runtime.rollback(context='request_bytes_preflight', error=error)
            result = []
        if not result and sequence:
            yield _status(request, 'failed', error='request_byte_budget_exceeded')
        for item in result:
            yield item
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
