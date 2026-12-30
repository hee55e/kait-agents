"""Stream recovery helpers for ConversationService."""

from __future__ import annotations

import copy
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import (
    is_non_tool_render_signal_segment_type,
    is_response_render_signal_segment_type,
    materialize_cognitive_segments_from_metadata,
    materialize_stream_content_from_metadata,
)
from kait_os_main.services.conversation.flow.execution.interrupted_persistence import (
    has_visible_content as _has_visible_content,
)
from kait_os_main.services.conversation.flow.execution.interrupted_persistence import (
    resolve_more_complete_stream_output,
)
from kait_os_main.services.conversation.flow.execution.interrupted_truth import (
    build_current_turn_truth_canonical_turn_transcript,
    build_interrupted_ai_metadata,
)
from kait_os_main.services.conversation.flow.session_sync import publish_session_sync_event
from kait_os_main.services.conversation.flow.terminal.terminal_processors import (
    resolve_assistant_content_from_canonical_turn_transcript,
)
from kait_os_main.services.execution.journal_writer import append_execution_event_isolated
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)


def _get_interrupted_recovery_session_factory():
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal


def _get_interrupted_message_persistence_service_cls():
    from kait_os_main.services.conversation.message_persistence import MessagePersistenceService

    return MessagePersistenceService


def _get_failsafe_recovery_session_factory():
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal


def _get_failsafe_message_persistence_service_cls():
    from kait_os_main.services.conversation.message_persistence import MessagePersistenceService

    return MessagePersistenceService


async def _upsert_personal_session_metadata(
    *,
    db: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
) -> Any:
    from sqlalchemy.exc import IntegrityError

    from kait_os_main.core.sessions.personal.session_binding import require_personal_session_binding
    from kait_os_main.crud.chat import crud_chat_session

    try:
        return await crud_chat_session.upsert_session(
            db=db,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
    except IntegrityError:
        # Two recovery tasks can concurrently admit the same fresh locator. The
        # database uniqueness constraint chooses the winner; after rollback,
        # re-run the canonical binding proof so the loser either observes the
        # same principal or fails with the domain-level owner error rather than
        # leaking a raw storage exception.
        await db.rollback()
        return await require_personal_session_binding(
            db,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            allow_create=False,
        )


async def _bind_personal_recovery_execution_state(
    *,
    db: Any,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
) -> None:
    normalized_execution_id = coerce_optional_text(execution_id)
    if not normalized_execution_id:
        return

    from kait_os_main.crud.execution import crud_execution_state

    try:
        execution_uuid = UUID(normalized_execution_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("Personal recovery requires a valid execution_id") from exc

    state = await crud_execution_state.update_execution_session_id(
        db,
        execution_uuid,
        UUID(str(session_id)),
        expected_user_id=UUID(str(user_id)),
        expected_ai_instance_id=UUID(str(ai_instance_id)),
    )
    if state is None:
        raise ValueError("Personal recovery requires an existing ExecutionState")


def _reset_tool_context() -> None:
    from kait_os_main.services.tools.tool_executor_service import reset_tool_context

    reset_tool_context()


def _clear_request_utcp_manuals() -> None:
    from kait_os_main.tools.tool_registry import clear_request_utcp_manuals

    clear_request_utcp_manuals()


TOKEN_ERROR_KEYWORDS = ("too long", "token limit", "exceeds", "maximum", "context length")


def is_token_error_message(error_message: str) -> bool:
    text = (error_message or "").lower()
    return any(keyword in text for keyword in TOKEN_ERROR_KEYWORDS)


def build_user_facing_error_message(*, error_message: str, is_token_error: bool) -> str:
    if is_token_error:
        return (
            "⚠️ 토큰 예산 초과\n\n"
            "시스템 프롬프트와 현재 입력이 모델의 토큰 한계를 초과했습니다.\n"
            "다음을 시도해보세요:\n"
            "- Context Filter 설정에서 불필요한 필터 비활성화\n"
            "- 프로젝트 파일 첨부 개수 줄이기\n"
            "- 현재 입력 길이 줄이기\n\n"
            f"상세 오류: {error_message}"
        )
    return f"오류가 발생했습니다: {error_message}"


def build_error_event_payload(
    *,
    user_message: str,
    error_message: str,
    error_type: str,
    is_token_error: bool,
    provider_raw_error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "message": user_message,
        "error_type": error_type,
        "raw_error": error_message,
        "is_token_error": is_token_error,
    }
    if provider_raw_error:
        payload["provider_raw_error"] = provider_raw_error
    return payload


def resolve_failsafe_target_session_id(*, request: Any) -> Any:
    if getattr(request, "world_session_id", None):
        return None
    return request.session_id


def _has_renderable_segments(segments: Any) -> bool:
    if not isinstance(segments, list) or not segments:
        return False
    for seg in segments:
        if isinstance(seg, dict):
            seg_content = seg.get("content")
            if _has_visible_content(seg_content):
                return True
            seg_type = seg.get("type")
            if str(seg_type or "").strip().lower().endswith("tool_call"):
                return True
            if is_non_tool_render_signal_segment_type(seg_type):
                return True
            # content가 비어도 error/hitl/visual_block 류는 렌더 의미가 있다.
            if is_response_render_signal_segment_type(seg_type) and not str(seg_type or "").strip().lower().endswith("tool_call"):
                return True
    return False


async def _append_interrupted_stream_journal_event(
    *,
    execution_id: str | None,
    session_id: Any,
    user_uuid: Any,
    ai_instance_id: Any,
    turn_id: str | None,
    message_id: Any,
    reason: str,
    resolved_content: Any,
    metadata_payload: dict[str, Any],
    canonical_turn_transcript: list[dict[str, Any]] | None,
    journal_event_type: str,
    journal_source: str,
) -> None:
    normalized_execution_id = coerce_optional_text(execution_id)
    if not normalized_execution_id:
        return

    normalized_turn_id = coerce_optional_text(turn_id) or coerce_optional_text(metadata_payload.get("turn_id"))
    idempotency_parts = [
        journal_source,
        journal_event_type,
        coerce_optional_text(reason) or "interrupted",
        normalized_turn_id or "no-turn",
        coerce_optional_text(message_id) or "draft",
    ]
    await append_execution_event_isolated(
        execution_id=normalized_execution_id,
        event_type=journal_event_type,
        source=journal_source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_uuid,
        turn_id=normalized_turn_id,
        data={
            "reason": reason,
            "interrupted": True,
            "message_id": coerce_optional_text(message_id),
            "content": copy.deepcopy(resolved_content),
            "metadata": copy.deepcopy(metadata_payload),
            "canonical_turn_transcript": copy.deepcopy(canonical_turn_transcript) if canonical_turn_transcript else None,
        },
        idempotency_key=":".join(idempotency_parts),
    )


async def persist_cancelled_stream_state(
    *,
    message_persistence: Any | None = None,
    db: Any | None = None,
    session_id: Any,
    user_uuid: Any,
    ai_instance_id: Any,
    message_id: Any,
    full_ai_response: Any,
    ui_response_stream: Any,
    processor_pipeline: list[dict[str, Any]] | None = None,
    last_cognitive_segments: list[dict[str, Any]] | None,
    cognitive_segments_log: list[dict[str, Any]] | None = None,
    response_metadata: dict[str, Any] | None = None,
    reason: str = "cancelled",
    execution_id: str | None = None,
    turn_id: str | None = None,
    journal_event_type: str = "pipeline_interrupted",
    journal_source: str = "conversation_stream_recovery",
    recovery_session_factory: Any | None = None,
    recovery_message_persistence_cls: Any | None = None,
    session_metadata_upsert: Any | None = None,
    execution_state_binding_upsert: Any | None = None,
    is_personal_session: bool = True,
) -> Any:
    if not is_personal_session:
        raise ValueError("World-session recovery must not use the personal ChatMessage writer")
    del processor_pipeline
    metadata_payload = build_interrupted_ai_metadata(
        last_cognitive_segments,
        reason=reason,
        trace_metadata={
            "execution_id": coerce_optional_text(execution_id),
            "turn_id": coerce_optional_text(turn_id),
        },
        base_metadata=response_metadata,
        cognitive_segments_log=cognitive_segments_log,
    )

    resolved_content = materialize_stream_content_from_metadata(
        metadata_payload,
        fallback_content=resolve_more_complete_stream_output(
            full_ai_response=full_ai_response,
            ui_response_stream=ui_response_stream,
        ),
    )
    canonical_turn_transcript = build_current_turn_truth_canonical_turn_transcript(
        metadata_payload=metadata_payload,
        assistant_output=resolved_content,
        interrupt_reason=reason,
    )
    resolved_content = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=resolved_content,
    )
    if canonical_turn_transcript:
        metadata_payload["canonical_turn_transcript"] = copy.deepcopy(canonical_turn_transcript)
        metadata_payload.pop("tool_logs", None)
    # Raw snapshot log is O(turn²) and write-only downstream (journal recovery
    # strips it, Studio ignores it); the materialized `cognitiveSegments` from
    # build_interrupted_ai_metadata carries the truth used above, so the raw log
    # is dropped whenever that materialized truth exists.
    if metadata_payload.get("cognitiveSegments"):
        metadata_payload.pop("cognitive_segments_log", None)

    has_content = _has_visible_content(resolved_content)
    has_segments = _has_renderable_segments(materialize_cognitive_segments_from_metadata(metadata_payload))
    has_canonical_transcript = bool(canonical_turn_transcript)

    # 응답 토큰/세그먼트가 전혀 없는 조기 취소에서는 빈 assistant 초안 생성 금지.
    if message_id is None and not has_content and not has_segments and not has_canonical_transcript:
        return None

    del db, message_persistence

    resolved_recovery_session_factory = recovery_session_factory or _get_interrupted_recovery_session_factory()
    resolved_recovery_message_persistence_cls = (
        recovery_message_persistence_cls or _get_interrupted_message_persistence_service_cls()
    )
    resolved_session_metadata_upsert = session_metadata_upsert or _upsert_personal_session_metadata
    resolved_execution_state_binding_upsert = (
        execution_state_binding_upsert or _bind_personal_recovery_execution_state
    )

    async with resolved_recovery_session_factory() as recovery_db:
        # Recovery is a write path, not an authorization escape hatch. Re-prove
        # or reserve the personal-session binding before the isolated journal
        # append. The reservation must commit first: retaining an uncommitted
        # ChatSession write while the isolated journal transaction starts can
        # deadlock SQLite, and a committed binding ensures that a durable
        # journal-first crash gap is never orphaned from its session owner.
        # World sessions have a separate owner/access contract and are not
        # interpreted as ChatSession.
        if is_personal_session:
            await resolved_session_metadata_upsert(
                db=recovery_db,
                session_id=session_id,
                user_id=user_uuid,
                ai_instance_id=ai_instance_id,
            )
            await resolved_execution_state_binding_upsert(
                db=recovery_db,
                execution_id=execution_id or metadata_payload.get("execution_id"),
                session_id=session_id,
                user_id=user_uuid,
                ai_instance_id=ai_instance_id,
            )
            await recovery_db.commit()

        await _append_interrupted_stream_journal_event(
            execution_id=execution_id or coerce_optional_text(metadata_payload.get("execution_id")),
            session_id=session_id,
            user_uuid=user_uuid,
            ai_instance_id=ai_instance_id,
            turn_id=turn_id,
            message_id=message_id,
            reason=reason,
            resolved_content=resolved_content if has_content else None,
            metadata_payload=metadata_payload,
            canonical_turn_transcript=canonical_turn_transcript,
            journal_event_type=journal_event_type,
            journal_source=journal_source,
        )

        recovery_message_persistence = resolved_recovery_message_persistence_cls(recovery_db, user_id=user_uuid)
        saved_id = await recovery_message_persistence.upsert_incremental_ai_message(
            session_id=session_id,
            user_id=user_uuid,
            ai_instance_id=ai_instance_id,
            message_id=message_id,
            content=resolved_content if has_content else None,
            ai_metadata=metadata_payload,
            canonical_turn_transcript=canonical_turn_transcript,
        )
        await recovery_db.commit()
        await publish_session_sync_event(
            recovery_db,
            user_uuid,
            session_id,
            logger,
            source="chat",
            delivery_status="persisted",
            ai_instance_id=ai_instance_id,
        )
        return saved_id


async def persist_failsafe_error_interaction(
    *,
    message_persistence: Any | None = None,
    target_session_id: Any,
    request: Any,
    user_uuid: Any,
    user_message: str,
    error_message: str,
    existing_user_message_id: Any | None = None,
    recovery_session_factory: Any | None = None,
    recovery_message_persistence_cls: Any | None = None,
    session_metadata_upsert: Any | None = None,
) -> None:
    del message_persistence
    if getattr(request, "world_session_id", None):
        raise ValueError("World-session errors must not use the personal failsafe writer")
    if user_uuid is None:
        raise ValueError("user_uuid is required for failsafe error interaction persistence")

    resolved_recovery_session_factory = recovery_session_factory or _get_failsafe_recovery_session_factory()
    resolved_recovery_message_persistence_cls = (
        recovery_message_persistence_cls or _get_failsafe_message_persistence_service_cls()
    )
    resolved_session_metadata_upsert = session_metadata_upsert or _upsert_personal_session_metadata

    async with resolved_recovery_session_factory() as recovery_db:
        await resolved_session_metadata_upsert(
            db=recovery_db,
            session_id=target_session_id,
            user_id=user_uuid,
            ai_instance_id=request.ai_instance_id,
        )
        recovery_message_persistence = resolved_recovery_message_persistence_cls(
            recovery_db,
            user_id=user_uuid,
        )
        if existing_user_message_id is None:
            await recovery_message_persistence.save_user_message(
                session_id=target_session_id,
                ai_instance_id=request.ai_instance_id,
                content=request.user_message,
                input_type="text",
                metadata=getattr(request, "metadata", None),
            )
        await recovery_message_persistence.save_ai_message(
            session_id=target_session_id,
            ai_instance_id=request.ai_instance_id,
            content=user_message,
            tokens_used=0,
            processing_time_ms=0,
            metadata={"error": error_message, "is_error_fallback": True},
        )
        await recovery_db.commit()


def cleanup_request_context(*, log: Any) -> None:
    try:
        _reset_tool_context()
        _clear_request_utcp_manuals()
    except Exception as cleanup_exc:
        log.debug(f"[ConversationService] Request context cleanup skipped: {cleanup_exc}")
