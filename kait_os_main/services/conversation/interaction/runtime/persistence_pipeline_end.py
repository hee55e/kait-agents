from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.timestamps import utc_now_iso


async def _should_suppress_completed_terminal_persistence(
    owner: Any,
    *,
    execution_id: str | None,
    is_interrupted: bool,
    get_execution_state,
    suppressed_statuses: tuple[Any, ...],
) -> bool:
    if is_interrupted:
        return False
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        return False
    try:
        execution_uuid = UUID(normalized_execution_id)
    except (TypeError, ValueError):
        return False

    state = await get_execution_state(owner.db, execution_uuid)
    if state is None:
        return False
    return state.status in suppressed_statuses


async def _resolve_pipeline_end_context(
    owner: Any,
    *,
    processed: Any,
    build_pipeline_end_state,
    strip_parsed_attachment_metadata,
    get_execution_state,
    suppressed_statuses: tuple[Any, ...],
    log,
) -> dict[str, Any] | None:
    """Resolve terminal persistence context and completed-after-interrupt suppression."""
    pipeline_state = build_pipeline_end_state(
        processed=processed,
        strip_parsed_attachment_metadata=strip_parsed_attachment_metadata,
        log=log,
    )
    is_interrupted = pipeline_state["is_interrupted"]
    should_suppress = await _should_suppress_completed_terminal_persistence(
        owner,
        execution_id=getattr(owner, "_current_execution_id", None),
        is_interrupted=is_interrupted,
        get_execution_state=get_execution_state,
        suppressed_statuses=suppressed_statuses,
    )
    if should_suppress:
        log.info(
            "[ConversationService] Suppressing completed terminal persistence for execution already marked interrupted/failed: %s",
            getattr(owner, "_current_execution_id", None),
        )
        return None

    pipeline_state["response_metadata"] = owner._attach_current_trace_identity(
        response_metadata=pipeline_state["response_metadata"]
    )
    return pipeline_state


async def _complete_suppressed_pipeline_end(
    *,
    request,
    session_id,
    request_info,
    pipeline_end_started: float,
    context_resolve_ms: int,
    complete_request_tracking,
    log,
) -> None:
    request_tracking_started = time.perf_counter()
    await complete_request_tracking(request_info=request_info)
    request_tracking_ms = int((time.perf_counter() - request_tracking_started) * 1000)
    total_ms = int((time.perf_counter() - pipeline_end_started) * 1000)
    log.info(
        "[ConversationService] _handle_pipeline_end exited without persistence total_ms=%d context_resolve_ms=%d",
        total_ms,
        context_resolve_ms,
    )
    emit_execution_trace(
        "conversation.pipeline_end_timing",
        status="skipped",
        session_id=str(session_id),
        world_session_id=str(request.world_session_id) if request.world_session_id else None,
        branch="none",
        skip_reason="context_suppressed",
        context_resolve_ms=context_resolve_ms,
        persistence_branch_ms=0,
        request_tracking_ms=request_tracking_ms,
        total_ms=total_ms,
    )


async def _persist_pipeline_end_branch(
    owner: Any,
    *,
    request,
    ai_instance,
    session_id,
    context: dict[str, Any],
    processing_time_ms,
    background_tasks,
    persistence_branch: str,
    resolve_ai_instance_name_for_persistence,
    log,
) -> bool:
    if persistence_branch == "world":
        ai_instance_name = resolve_ai_instance_name_for_persistence(
            ai_instance=ai_instance,
            request=request,
        )
        await owner._handle_world_session_response(
            request=request,
            ai_instance=ai_instance,
            ai_instance_name=ai_instance_name,
            full_ai_response=context["full_ai_response"],
            processing_time_ms=processing_time_ms,
            response_metadata=context["response_metadata"],
        )
        owner._terminal_persisted = True
        return True

    log.info("[ConversationService] About to call _handle_personal_session_response")
    return bool(await owner._handle_personal_session_response(
        request=request,
        ai_instance=ai_instance,
        session_id=session_id,
        full_ai_response=context["full_ai_response"],
        persistable_processors=context["persistable_processors"],
        processing_time_ms=processing_time_ms,
        ai_attachments=context["ai_attachments"],
        background_tasks=background_tasks,
        response_metadata=context["response_metadata"],
        pipeline_state=context["pipeline_state"],
        override_cognitive_segments=context["override_cognitive_segments"],
        is_interrupted=context["is_interrupted"],
        interrupt_reason=context["interrupt_reason"],
        worker_wait_terminal_authority=context.get("worker_wait_terminal_authority"),
    ))


async def _complete_persisted_pipeline_end(
    owner: Any,
    *,
    request,
    session_id,
    request_info,
    context: dict[str, Any],
    pipeline_end_started: float,
    context_resolve_ms: int,
    persistence_branch: str,
    persistence_branch_ms: int,
    complete_request_tracking,
    log,
) -> None:
    request_tracking_started = time.perf_counter()
    await complete_request_tracking(request_info=request_info)
    request_tracking_ms = int((time.perf_counter() - request_tracking_started) * 1000)
    total_ms = int((time.perf_counter() - pipeline_end_started) * 1000)
    log.info(
        "[ConversationService] _handle_pipeline_end timings branch=%s context_resolve_ms=%d "
        "persistence_branch_ms=%d request_tracking_ms=%d total_ms=%d",
        persistence_branch,
        context_resolve_ms,
        persistence_branch_ms,
        request_tracking_ms,
        total_ms,
    )
    emit_execution_trace(
        "conversation.pipeline_end_timing",
        status="ok",
        session_id=str(session_id),
        world_session_id=str(request.world_session_id) if request.world_session_id else None,
        branch=persistence_branch,
        context_resolve_ms=context_resolve_ms,
        persistence_branch_ms=persistence_branch_ms,
        request_tracking_ms=request_tracking_ms,
        total_ms=total_ms,
        is_interrupted=bool(context.get("is_interrupted")),
        interrupt_reason=context.get("interrupt_reason"),
        persistable_processor_count=len(context.get("persistable_processors") or []),
        terminal_persisted=bool(getattr(owner, "_terminal_persisted", False)),
    )


async def handle_pipeline_end(
    owner: Any,
    *,
    request,
    ai_instance,
    session_id,
    processed,
    processing_time_ms,
    background_tasks,
    request_info,
    build_pipeline_end_state,
    strip_parsed_attachment_metadata,
    complete_request_tracking,
    get_execution_state,
    suppressed_statuses: tuple[Any, ...],
    resolve_ai_instance_name_for_persistence,
    log,
) -> bool:
    """Coordinate terminal pipeline persistence while keeping the public mixin thin."""
    pipeline_end_started = time.perf_counter()
    # Capture once on the server's successful terminal event, before persistence
    # waits or retries. The verified finality builder decides whether it can be used.
    observed_completed_at = (
        utc_now_iso() if isinstance(processed, dict) and processed.get("event") == "pipeline_end" else None
    )
    log.info(
        "[ConversationService] _handle_pipeline_end called - world_session: %s",
        request.world_session_id is not None,
    )
    context_resolve_started = time.perf_counter()
    context = await _resolve_pipeline_end_context(
        owner,
        processed=processed,
        build_pipeline_end_state=build_pipeline_end_state,
        strip_parsed_attachment_metadata=strip_parsed_attachment_metadata,
        get_execution_state=get_execution_state,
        suppressed_statuses=suppressed_statuses,
        log=log,
    )
    context_resolve_ms = int((time.perf_counter() - context_resolve_started) * 1000)
    if context is None:
        await _complete_suppressed_pipeline_end(
            request=request,
            session_id=session_id,
            request_info=request_info,
            pipeline_end_started=pipeline_end_started,
            context_resolve_ms=context_resolve_ms,
            complete_request_tracking=complete_request_tracking,
            log=log,
        )
        return False

    persistence_branch_started = time.perf_counter()
    persistence_branch = "world" if request.world_session_id else "personal"
    if persistence_branch == "personal":
        metadata = dict(context["response_metadata"] or {})
        metadata.pop("_observed_personal_answer_completed_at", None)
        if observed_completed_at is not None and not context["is_interrupted"]:
            metadata["_observed_personal_answer_completed_at"] = observed_completed_at
        context["response_metadata"] = metadata
    persistence_completed = await _persist_pipeline_end_branch(
        owner,
        request=request,
        ai_instance=ai_instance,
        session_id=session_id,
        context=context,
        processing_time_ms=processing_time_ms,
        background_tasks=background_tasks,
        persistence_branch=persistence_branch,
        resolve_ai_instance_name_for_persistence=resolve_ai_instance_name_for_persistence,
        log=log,
    )
    persistence_branch_ms = int((time.perf_counter() - persistence_branch_started) * 1000)
    await _complete_persisted_pipeline_end(
        owner,
        request=request,
        session_id=session_id,
        request_info=request_info,
        context=context,
        pipeline_end_started=pipeline_end_started,
        context_resolve_ms=context_resolve_ms,
        persistence_branch=persistence_branch,
        persistence_branch_ms=persistence_branch_ms,
        complete_request_tracking=complete_request_tracking,
        log=log,
    )
    return bool(persistence_completed)
