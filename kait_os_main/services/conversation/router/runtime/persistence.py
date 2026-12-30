from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.repositories.message_repository import MessageRepository
from kait_os_main.core.common.resource_access import get_or_404, verify_ownership
from kait_os_main.core.common.session_history_read_model import get_session_display_message_counts
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.schemas.chat_memory import (
    ChatMessageHistoryPageResponse, ChatMessageResponse, ChatMessageUpdate, SteeringHistoryAnnotation,
)
from kait_os_main.schemas.chat_session import ChatSession as ChatSessionMeta
from kait_os_main.schemas.chat_session import ChatSessionListResponse
from kait_os_main.schemas.chat_session import ChatSessionUpdate
from kait_os_main.schemas.conversation import (
    SaveInterruptedMessageRequest,
)
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.execution_backend import get_inprocess_task

from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
    scrub_parent_session_snapshots_for_history_delete,
)
from kait_os_main.services.execution.hitl_runtime_state import (
    build_session_hitl_residue,
    build_session_live_hitl_actionability,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    _build_session_runtime_hitl_surfaces_batch,
    build_runtime_pending_input_fields,
    build_session_runtime_summary_fields,
    publish_session_runtime_state_event_snapshot,
)
from .interrupted_ops import (
    is_duplicate_interrupted_response,
    load_latest_session_message,
    resolve_interrupted_reconciliation_anchor,
    save_interrupted_turn,
    try_complete_existing_interrupted_turn,
    try_complete_pending_user_message,
)
from .message_mutations import (
    delete_conversation_turn as _delete_conversation_turn_impl,
    delete_message as _delete_message_impl,
    update_message as _update_message_impl,
)
from .save_interrupted_message_impl import save_interrupted_message as _save_interrupted_message_impl
from .session_runtime_ops import (
    compact_session as _compact_session_impl,
    delete_conversation_history as _delete_conversation_history_impl,
    get_session_runtime_status as _get_session_runtime_status_impl,
    get_token_ledger_history as _get_token_ledger_history_impl,
    interrupt_session_runtime as _interrupt_session_runtime_impl,
)
from .persistence_helpers import cleanup_session_bound_triggers, notify_execution_cancellations


DEFAULT_CONVERSATION_HISTORY_OPEN_LIMIT = 64
DEFAULT_CONVERSATION_HISTORY_PAGE_LIMIT = 200
MAX_CONVERSATION_HISTORY_OPEN_LIMIT = 1000


def _normalize_conversation_history_limit(limit: int | None, *, default_limit: int) -> int:
    if isinstance(limit, bool):
        return default_limit
    try:
        parsed = int(limit) if limit is not None else default_limit
    except (TypeError, ValueError):
        return default_limit
    return max(1, min(parsed, MAX_CONVERSATION_HISTORY_OPEN_LIMIT))


def _normalize_conversation_history_open_limit(limit: int | None) -> int:
    return _normalize_conversation_history_limit(
        limit,
        default_limit=DEFAULT_CONVERSATION_HISTORY_OPEN_LIMIT,
    )


def _normalize_conversation_history_page_limit(limit: int | None) -> int:
    return _normalize_conversation_history_limit(
        limit,
        default_limit=DEFAULT_CONVERSATION_HISTORY_PAGE_LIMIT,
    )


async def _load_session_runtime_summary_dependencies(
    service: "ConversationRouterPersistenceService",
    *,
    ai_instance_id: UUID,
    session_ids: list[UUID],
    include_runtime_summary: bool,
) -> tuple[
    dict[str, list[object]],
    dict[str, object | None],
    dict[str, object | None],
]:
    if not include_runtime_summary:
        return {}, {}, {}

    active_states_by_session: dict[str, list[object]] = {}
    active_executions = await crud_execution_state.get_active_executions(
        db=service.db,
        user_id=service.user_id,
        ai_instance_id=ai_instance_id,
    )
    for state in active_executions:
        if getattr(state, "ai_instance_id", None) != ai_instance_id:
            continue
        session_key = str(getattr(state, "session_id", "") or "").strip()
        if not session_key:
            continue
        active_states_by_session.setdefault(session_key, []).append(state)

    runtime_actionability, runtime_residue = await _build_session_runtime_hitl_surfaces_batch(
        db=service.db,
        session_ids=session_ids,
        user_id=service.user_id,
    )
    return active_states_by_session, runtime_actionability, runtime_residue


def _build_chat_session_summaries(
    *,
    ai_instance_id: UUID,
    session_ids: list[UUID],
    summaries_dict: dict[UUID, dict[str, object]],
    display_message_counts: dict[UUID, int],
    active_states_by_session: dict[str, list[object]],
    runtime_actionability_by_session: dict[str, object | None],
    runtime_residue_by_session: dict[str, object | None],
    include_runtime_summary: bool,
) -> list[dict[str, object]]:
    session_summaries: list[dict[str, object]] = []
    for session_id in session_ids:
        summary_data = summaries_dict.get(session_id)
        if not summary_data:
            continue
        session_key = str(session_id)
        runtime_summary = (
            build_session_runtime_summary_fields(
                active_states_by_session.get(session_key, []),
                runtime_actionability=runtime_actionability_by_session.get(session_key),
                runtime_residue=runtime_residue_by_session.get(session_key),
            )
            if include_runtime_summary
            else {}
        )
        display_message_count = int(
            display_message_counts.get(session_id, summary_data["message_count"]) or 0
        )
        session_summaries.append(
            {
                "session_id": session_id,
                "ai_instance_id": ai_instance_id,
                "message_count": summary_data["message_count"],
                "display_message_count": display_message_count,
                "last_message_time": summary_data["last_message_time"],
                "duration_minutes": summary_data["duration_minutes"],
                "preview": f"{display_message_count}개 메시지",
                "name": summary_data.get("name"),
                "summary": summary_data.get("summary"),
                "updated_at": summary_data.get("updated_at"),
                "is_pinned": bool(summary_data.get("is_pinned")),
                "pinned_at": summary_data.get("pinned_at"),
                **runtime_summary,
            }
        )
    return session_summaries


async def publish_session_sync_event(db, user_id, session_id, logger):
    from ..flows.session_sync import publish_session_sync_event as _publish_session_sync_event_impl

    return await _publish_session_sync_event_impl(db, user_id, session_id, logger)


class ConversationRouterPersistenceService:
    """Conversation 라우터의 영속/조회 책임 전담."""

    DEFAULT_HISTORY_LIMIT = DEFAULT_CONVERSATION_HISTORY_OPEN_LIMIT
    DEFAULT_HISTORY_PAGE_LIMIT = DEFAULT_CONVERSATION_HISTORY_PAGE_LIMIT
    MAX_HISTORY_LIMIT = MAX_CONVERSATION_HISTORY_OPEN_LIMIT

    def __init__(self, *, db: AsyncSession, current_user, logger):
        self.db = db
        self.current_user = current_user
        self.user_id = self._resolve_current_user_id(current_user)
        self.logger = logger

    @staticmethod
    def _resolve_current_user_id(current_user) -> UUID | None:
        if current_user is None:
            return None

        raw_dict = getattr(current_user, "__dict__", None)
        if isinstance(raw_dict, dict) and raw_dict.get("user_id") is not None:
            return raw_dict.get("user_id")

        try:
            from sqlalchemy import inspect as sa_inspect

            state = sa_inspect(current_user)
            state_dict = getattr(state, "dict", None)
            if isinstance(state_dict, dict) and state_dict.get("user_id") is not None:
                return state_dict.get("user_id")
        except Exception:
            pass

        try:
            return getattr(current_user, "user_id", None)
        except Exception:
            return None

    async def update_session_metadata(self, session_id: UUID, payload: ChatSessionUpdate) -> ChatSessionMeta:
        msgs = await crud_chat_memory.get_recent_messages_for_session(self.db, session_id, recent_count=1)
        if not msgs or len(msgs) == 0:
            raise HTTPException(status_code=404, detail="세션에 대한 메시지가 없습니다.")

        ai_instance_id = msgs[0].ai_instance_id
        result = await crud_chat_session.upsert_session(
            db=self.db,
            session_id=session_id,
            user_id=self.user_id,
            ai_instance_id=ai_instance_id,
            name=payload.name,
            summary=payload.summary,
            overwrite_name=payload.name is not None,
            overwrite_summary=payload.summary is not None,
            is_pinned=payload.is_pinned,
            overwrite_is_pinned=payload.is_pinned is not None,
        )
        await self.db.commit()
        await publish_session_sync_event(self.db, self.user_id, session_id, self.logger)

        return ChatSessionMeta(
            session_id=result.session_id,
            user_id=result.user_id,
            ai_instance_id=result.ai_instance_id,
            name=result.name,
            summary=result.summary,
            is_pinned=bool(getattr(result, "is_pinned", False)),
            pinned_at=getattr(result, "pinned_at", None),
            created_at=result.created_at,
            updated_at=result.updated_at,
        )

    async def get_ai_instance_sessions(
        self,
        ai_instance_id: UUID,
        days_back: int | None,
        limit: int | None,
        offset: int | None = None,
        *,
        include_display_message_counts: bool = True,
        include_runtime_summary: bool = True,
    ) -> ChatSessionListResponse:
        try:
            self.logger.info("Loading sessions for AI instance %s", ai_instance_id)

            ai_instance = await get_or_404(
                crud_cognitive_architecture.get_ai_instance,
                db=self.db,
                ai_instance_id=ai_instance_id,
                detail="지정된 AI 인스턴스를 찾을 수 없습니다.",
            )
            verify_ownership(ai_instance, self.user_id, "AI 인스턴스")

            session_query_kwargs = {
                "db": self.db,
                "ai_instance_id": ai_instance_id,
                "user_id": self.user_id,
                "days_back": days_back,
                "limit": limit,
                "pinned_first": True,
            }
            if offset is not None:
                session_query_kwargs["offset"] = offset

            sessions = await crud_chat_memory.get_sessions_for_ai_instance(**session_query_kwargs)

            summaries_dict = await crud_chat_memory.get_sessions_summaries_batch(
                db=self.db, session_ids=sessions, user_id=self.user_id
            )
            display_message_counts = (
                await get_session_display_message_counts(
                    MessageRepository(self.db),
                    session_ids=sessions,
                    user_id=self.user_id,
                )
                if include_display_message_counts
                else {}
            )
            active_states_by_session, runtime_actionability_by_session, runtime_residue_by_session = await _load_session_runtime_summary_dependencies(
                self,
                ai_instance_id=ai_instance_id,
                session_ids=sessions,
                include_runtime_summary=include_runtime_summary,
            )
            session_summaries = _build_chat_session_summaries(
                ai_instance_id=ai_instance_id,
                session_ids=sessions,
                summaries_dict=summaries_dict,
                display_message_counts=display_message_counts,
                active_states_by_session=active_states_by_session,
                runtime_actionability_by_session=runtime_actionability_by_session,
                runtime_residue_by_session=runtime_residue_by_session,
                include_runtime_summary=include_runtime_summary,
            )

            return ChatSessionListResponse(
                ai_instance_id=ai_instance_id,
                sessions=session_summaries,
                total_count=len(session_summaries),
                filters_applied={
                    "days_back": days_back,
                    "limit": limit,
                    **({"offset": offset} if offset is not None else {}),
                },
                message=(
                    f"{len(session_summaries)}개의 세션을 찾았습니다."
                    if session_summaries
                    else "저장된 대화가 없습니다."
                ),
            )
        except HTTPException:
            raise
        except Exception as exc:
            self.logger.error("Error retrieving sessions: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"세션 목록 조회 실패: {str(exc)}") from exc

    async def get_conversation_history(
        self,
        session_id: UUID,
        *,
        limit: int | None = DEFAULT_CONVERSATION_HISTORY_OPEN_LIMIT,
    ) -> list[ChatMessageResponse]:
        try:
            normalized_limit = _normalize_conversation_history_open_limit(limit)
            self.logger.info(
                "Loading bounded conversation history for session %s (limit=%s)",
                session_id,
                normalized_limit,
            )

            repo = MessageRepository(self.db)
            history = await repo.get_session_history(
                session_id=session_id,
                limit=normalized_limit,
            )

            if len(history) > normalized_limit:
                self.logger.info(
                    "Conversation history read-model returned %s rows for session %s beyond open limit %s; preserving authoritative read-model window.",
                    len(history),
                    session_id,
                    normalized_limit,
                )

            if not history:
                self.logger.info("No history found for session %s", session_id)
                return []

            self.logger.info(
                "Retrieved %s bounded messages for session %s (limit=%s)",
                len(history),
                session_id,
                normalized_limit,
            )

            return await self._project_history_page(session_id, history)
        except Exception as exc:
            self.logger.error("Error retrieving conversation history: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="대화 기록을 불러오는 중 오류가 발생했습니다."
            ) from exc

    async def _visible_restart_anchor(
        self, session_id: UUID, source_id: UUID, ai_id: UUID, turn_id: str,
        anchor_id: UUID, answers: dict[UUID, ChatMessageResponse],
    ) -> ChatMessageResponse | None:
        """Resolve a hidden storage tail through the same display reader as scrollback."""
        from kait_os_main.core.common.session_history_read_model import has_explicit_terminal_assistant_finality
        from kait_os_main.db_models.chat_memory import ChatMessage

        if anchor_id in answers:
            return answers[anchor_id]
        # The global last assistant may be an empty placeholder or a closed
        # call replay. Only a proven display omission permits an earlier ID;
        # never fall back to the last answer of an arbitrary page.
        tail = await self.db.get(ChatMessage, anchor_id)
        if tail is None:
            return None
        meta = tail.message_metadata or {}
        if (meta.get("turn_id") != turn_id or meta.get("synthetic_interrupted")
                or has_explicit_terminal_assistant_finality(meta)
                or meta.get("interrupt_reason") not in (None, "", "backend_restart_orphaned_execution")):
            return None
        page = await MessageRepository(self.db).get_session_history_page_before(
            session_id, before_message_order=tail.message_order + 1, limit=1,
            min_message_order=min(item.message_order for item in answers.values()),
        )
        for row in reversed(page["items"]):
            if row["sender_type"] == "tool":
                continue
            item = answers.get(UUID(row["message_id"]))
            if item is None:
                return None
            stored = await self.db.get(ChatMessage, item.message_id)
            if (stored is not None and stored.session_id == session_id and stored.user_id == self.user_id
                    and stored.ai_instance_id == ai_id and stored.message_metadata.get("execution_id") == str(source_id)
                    and stored.message_metadata.get("turn_id") == turn_id):
                return item
            return None
        return None

    async def _mark_restart_history_holds(self, session_id: UUID, answers: dict[UUID, ChatMessageResponse]) -> None:
        """Display only: a persisted tool turn bypasses missing-turn reconstruction."""
        from sqlalchemy import String, cast, select
        from sqlalchemy.orm import aliased

        from kait_os_main.core.common.session_history_read_model import has_explicit_terminal_assistant_finality
        from kait_os_main.db_models.chat_memory import ChatMessage
        from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition, ExecutionState, ExecutionStatus
        from kait_os_main.services.execution.runtime_continuity import RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION

        sources = set()
        for item in answers.values():
            try:
                sources.add(UUID(str(item.message_metadata["execution_id"])))
            except ValueError:
                continue
        if not sources:
            return

        # Seek the storage tail globally before resolving any display suppression.
        state = ExecutionState
        child = aliased(ExecutionState)
        last_answer = select(ChatMessage.message_id).where(
            ChatMessage.session_id == session_id, ChatMessage.user_id == self.user_id,
            ChatMessage.ai_instance_id == state.ai_instance_id,
            ChatMessage.message_metadata["execution_id"].as_string() == cast(state.execution_id, String),
            ChatMessage.sender_type.in_(("assistant", "ai")) | ChatMessage.sender_type.startswith("ai:"),
        ).order_by(ChatMessage.message_order.desc()).limit(1).correlate(state).scalar_subquery()
        held = ExecutionRecoveryDisposition.VERIFICATION_REQUIRED
        records = await self.db.execute(select(
            state.execution_id, state.ai_instance_id, state.error_info, last_answer,
        ).where(
            state.user_id == self.user_id, state.session_id == session_id, state.execution_id.in_(sources),
            state.status == ExecutionStatus.INTERRUPTED, state.recovery_disposition == held,
            state.error_info["reason_category"].as_string() == "restart_recovery",
            state.error_info["reason"].as_string() == "backend_restart_orphaned_execution",
            ~select(child.execution_id).where(child.recovery_source_execution_id == state.execution_id).exists(),
        ))
        for source_id, ai_id, error, anchor_id in records:
            if anchor_id is None or error.get("continuation_execution_id") or error.get("explicit_user_action"):
                continue
            capsule = error.get("runtime_resume_capsule")
            if not isinstance(capsule, dict) or capsule.get("schema_version") != RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION:
                continue
            scope, decision = capsule.get("scope"), capsule.get("recovery_decision")
            if not isinstance(scope, dict) or not isinstance(decision, dict):
                continue
            turn_id = scope.get("source_turn_id")
            if not (
                scope.get("session_id") == str(session_id) and scope.get("ai_instance_id") == str(ai_id)
                and scope.get("source_execution_id") == str(source_id) and isinstance(turn_id, str) and turn_id
                and decision.get("disposition") == held and decision.get("automatic_continuation_admitted") is False
            ):
                continue
            reason = decision.get("reason")
            if reason == "restart_journal_tail_foreign_session_boundary":
                marker = "restart_history_later_activity"
            elif reason in (
                "restart_journal_tail_incomplete_durable_occurrence", "restart_journal_tail_incomplete_cut",
                "restart_journal_tail_occurrence_order_conflict", "restart_journal_tail_projection_incomplete",
            ):
                marker = "restart_history_unverified"
            else:
                continue
            item = await self._visible_restart_anchor(session_id, source_id, ai_id, turn_id, anchor_id, answers)
            if item is None:
                continue
            meta = item.message_metadata
            if (meta.get("execution_id") == str(source_id) and meta.get("turn_id") == turn_id
                    and meta.get("interrupt_reason") in (None, "", "backend_restart_orphaned_execution")
                    and not has_explicit_terminal_assistant_finality(meta)):
                item.message_metadata = {**meta, "interrupted": True, "interrupt_reason": marker}

    async def _project_history_page(self, session_id: UUID, rows: list[dict]) -> list[ChatMessageResponse]:
        from kait_os_main.services.execution.actor_input_transition_barrier import (
            read_personal_steering_history_annotations,
        )
        from kait_os_main.services.execution.durable_transition_barrier import DurableTransitionVerificationRequired
        from kait_os_main.services.execution.journal_recovery import project_missing_restart_history

        if self.user_id is not None:
            rows = await project_missing_restart_history(
                self.db, session_id=session_id, user_id=self.user_id, history_rows=rows,
            )
        items = [self._chat_message_response_from_history_row(session_id=session_id, row=row) for row in rows]
        if self.user_id is not None:
            from kait_os_main.services.conversation.results import describe_message_results, is_result_message

            eligible = [item for item in items if is_result_message(item)]
            results = await describe_message_results(
                self.db, user_id=self.user_id, session_id=session_id,
                message_ids={item.message_id for item in eligible},
            )
            for item in eligible:
                item.results = results.get(item.message_id)
                item.result = item.results[0] if item.results else None
        # Only execution-bound, durable answers can own display annotations.
        answers = {item.message_id: item for item in items if (
            (item.sender_type == "assistant" or item.sender_type.split(":", 1)[0] == "ai")
            and item.message_metadata.get("execution_id")
            and not item.message_metadata.get("synthetic_interrupted")
        )}
        if answers and self.user_id is not None:
            await self._mark_restart_history_holds(session_id, answers)
            try:
                annotations = await read_personal_steering_history_annotations(
                    self.db, user_id=self.user_id, session_id=session_id, assistant_message_ids=set(answers),
                )
            except DurableTransitionVerificationRequired:
                self.logger.warning("Unverified personal steering annotation for session %s", session_id)
                return items
            for item in items:
                if item.message_id in annotations:
                    item.steering_annotations = [SteeringHistoryAnnotation(**value) for value in annotations[item.message_id]]
        return items
    @staticmethod
    def _chat_message_response_from_history_row(
        *,
        session_id: UUID,
        row: dict,
    ) -> ChatMessageResponse:
        return ChatMessageResponse(
            message_id=row.get("message_id"),
            session_id=session_id,
            sender_type=str(row.get("sender_type") or "assistant"),
            content=row.get("content") or "",
            message_order=int(row.get("message_order") or 0),
            timestamp=row.get("timestamp"),
            message_metadata=row.get("message_metadata") if isinstance(row.get("message_metadata"), dict) else {},
            processing_time_ms=row.get("processing_time_ms")
            if isinstance(row.get("processing_time_ms"), int)
            else None,
            tool_calls=row.get("tool_calls") if isinstance(row.get("tool_calls"), list) else None,
            tool_call_id=row.get("tool_call_id") if isinstance(row.get("tool_call_id"), str) else None,
            segments=row.get("segments") if isinstance(row.get("segments"), list) else None,
        )

    async def get_conversation_history_page_before(
        self,
        session_id: UUID,
        *,
        before_message_order: int,
        limit: int | None = DEFAULT_CONVERSATION_HISTORY_PAGE_LIMIT,
    ) -> ChatMessageHistoryPageResponse:
        try:
            normalized_limit = _normalize_conversation_history_page_limit(limit)
            repo = MessageRepository(self.db)
            page = await repo.get_session_history_page_before(
                session_id=session_id,
                before_message_order=before_message_order,
                limit=normalized_limit,
            )
            items = await self._project_history_page(
                session_id, [row for row in page.get("items", []) if isinstance(row, dict)],
            )
            return ChatMessageHistoryPageResponse(
                session_id=session_id,
                items=items,
                limit=normalized_limit,
                before_message_order=int(page.get("before_message_order") or before_message_order),
                oldest_message_order=page.get("oldest_message_order")
                if isinstance(page.get("oldest_message_order"), int)
                else None,
                newest_message_order=page.get("newest_message_order")
                if isinstance(page.get("newest_message_order"), int)
                else None,
                next_before_message_order=page.get("next_before_message_order")
                if isinstance(page.get("next_before_message_order"), int)
                else None,
                has_more=bool(page.get("has_more")),
            )
        except Exception as exc:
            self.logger.error("Error retrieving older conversation history page: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="이전 대화 기록을 불러오는 중 오류가 발생했습니다.",
            ) from exc

    async def get_token_ledger_history(self, session_id: UUID, limit: int = 200) -> dict:
        return await _get_token_ledger_history_impl(self, session_id=session_id, limit=limit)

    async def compact_session(self, session_id: UUID, payload) -> object:
        return await _compact_session_impl(
            self,
            session_id=session_id,
            payload=payload,
            publish_session_sync_event_impl=publish_session_sync_event,
        )

    async def delete_conversation_history(self, session_id: UUID) -> dict:
        return await _delete_conversation_history_impl(
            self,
            session_id=session_id,
            cleanup_session_bound_triggers_impl=cleanup_session_bound_triggers,
            event_bus_factory=get_event_bus,
            get_inprocess_task_impl=get_inprocess_task,
            notify_execution_cancellations_impl=notify_execution_cancellations,
            publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot,
            publish_session_sync_event_impl=publish_session_sync_event,
            scrub_parent_session_snapshots_impl=scrub_parent_session_snapshots_for_history_delete,
        )

    async def interrupt_session_runtime(self, session_id: UUID) -> dict[str, object]:
        return await _interrupt_session_runtime_impl(
            self,
            session_id=session_id,
            publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot,
        )

    async def get_session_runtime_status(self, session_id: UUID) -> dict[str, object]:
        return await _get_session_runtime_status_impl(
            self,
            session_id=session_id,
            build_session_live_hitl_actionability_impl=build_session_live_hitl_actionability,
            build_session_hitl_residue_impl=build_session_hitl_residue,
        )

    async def save_interrupted_message(self, payload: SaveInterruptedMessageRequest) -> dict:
        return await _save_interrupted_message_impl(self, payload)

    async def update_message(self, message_id: UUID, payload: ChatMessageUpdate) -> dict:
        return await _update_message_impl(self, message_id=message_id, payload=payload)

    async def delete_message(self, message_id: UUID) -> dict:
        return await _delete_message_impl(self, message_id=message_id)

    async def delete_conversation_turn(self, message_id: UUID) -> dict:
        return await _delete_conversation_turn_impl(self, message_id=message_id)
