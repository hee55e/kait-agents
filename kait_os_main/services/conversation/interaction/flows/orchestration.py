from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.message_actor import with_actor_metadata
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.core.sessions.personal.session_binding import (
    PersonalSessionBindingError,
    require_personal_session_binding,
)
from kait_os_main.core.sessions.world.session_binding import (
    WorldSessionBindingError,
    require_world_session_binding,
)
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    capture_request_skill_filter_params,
    capture_request_utcp_manual_filter_params,
    record_current_request_info,
    record_canonical_turn_request,

    get_current_turn_runtime,
    record_turn_storage_admission,
)
from kait_os_main.services.conversation.flow import (
    merge_inline_images_into_request_attachments as _merge_inline_images_into_request_attachments,
)
from kait_os_main.services.conversation.flow import (
    persist_request_attachments_with_urls as _persist_request_attachments_with_urls,
)
from kait_os_main.services.conversation.flow import (
    promote_temporary_runtime_image_refs as _promote_temporary_runtime_image_refs,
)
from kait_os_main.tools.tool_registry import REQUEST_UTCP_MANUAL_FILTER_PARAM_KEYS
from kait_os_main.utils.sse_helper import sse

from .orchestration_stream import ConversationOrchestrationStreamMixin

logger = logging.getLogger(__name__)


class ConversationOrchestrationRequestMixin:
    async def _run_in_phase_db_scope(self, phase: str, operation, /, *args, **kwargs):
        if self.unit_of_work is None:
            return await operation(*args, **kwargs)
        async with self._require_unit_of_work().open(phase) as phase_db:
            previous_db = self.db
            self.db = phase_db
            try:
                return await operation(*args, **kwargs)
            finally:
                self.db = previous_db


    async def _capture_goal_publication_preflight(
        self,
        *,
        request: ConversationTurnRequest,
        session_id: UUID,
    ) -> None:
        runtime = get_current_turn_runtime()
        if runtime is None:
            raise RuntimeError("Goal publication preflight requires an active turn runtime")
        if request.world_session_id:
            return
        from kait_os_main.services.execution.goal_finalization_gate import GoalFinalizationGate

        decision = await GoalFinalizationGate().evaluate_publication(
            self.db,
            world_session_id=request.world_session_id,
            user_id=self._user_uuid,
            session_id=session_id,
            execution_id=runtime.execution_id,
        )
        runtime.goal_publication_held_at_start = not decision.may_publish
        runtime.goal_publication_reason = decision.reason
        goal = decision.goal if isinstance(decision.goal, dict) else {}
        runtime.goal_publication_goal_id = str(goal.get("goal_id") or "").strip() or None

    @staticmethod
    def _resolve_owner_display_name(user: Any) -> str | None:
        """Owner name for the model-visible request actor.

        ``username``/``full_name`` are free-form profile fields, so the shared
        profile screening owner decides whether they may be projected.
        """
        if user is None:
            return None
        username = str(getattr(user, "username", "") or "").strip()
        if username and not is_credential_bearing_text(username):
            return username
        full_name = str(getattr(user, "full_name", "") or "").strip()
        if full_name and not is_credential_bearing_text(full_name):
            return full_name
        email = str(getattr(user, "email", "") or "").strip()
        if "@" in email:
            local = email.split("@", 1)[0].strip()
            return local if local and not is_credential_bearing_text(local) else None
        return None

    def _ensure_request_actor_metadata(self, request: ConversationTurnRequest) -> ConversationTurnRequest:
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        next_metadata: dict[str, Any] = dict(metadata)

        actor_payload = next_metadata.get("actor")
        owner_name = self._resolve_owner_display_name(getattr(self, "user", None))
        if not isinstance(actor_payload, dict):
            owner_actor: dict[str, Any] = {
                "kind": "owner_user",
                "origin": "human_input",
            }
            if self._user_uuid:
                owner_actor["id"] = str(self._user_uuid)
                owner_actor["account_id"] = str(self._user_uuid)
            if owner_name:
                owner_actor["name"] = owner_name
            next_metadata["actor"] = owner_actor
        else:
            actor_kind = str(actor_payload.get("kind") or actor_payload.get("type") or "").strip().lower()
            if actor_kind in {"owner_user", "user", "human", "account_owner", "self_user"} and owner_name:
                if not str(actor_payload.get("name") or "").strip():
                    patched_actor = dict(actor_payload)
                    patched_actor["name"] = owner_name
                    next_metadata["actor"] = patched_actor

        normalized_metadata = with_actor_metadata(
            next_metadata,
            sender_type="user",
            sender_id=self._user_uuid,
            ai_instance_id=request.ai_instance_id,
        )
        return request.model_copy(update={"metadata": normalized_metadata})


    @staticmethod
    def _attach_admitted_execution_identity(
        request: ConversationTurnRequest,
        *,
        execution_id: str | None,
    ) -> ConversationTurnRequest:
        """Persist the execution identity on the canonical request used by both user-row writes."""

        normalized_execution_id = str(execution_id or "").strip()
        if not normalized_execution_id:
            return request
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        if str(metadata.get("execution_id") or "").strip() == normalized_execution_id:
            return request
        next_metadata = dict(metadata)
        next_metadata["execution_id"] = normalized_execution_id
        return request.model_copy(update={"metadata": next_metadata})

    @staticmethod
    def _is_delegated_turn_request(request: ConversationTurnRequest) -> bool:
        """agent delegation 실행인지 판별."""
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        source = str(metadata.get("source") or "").strip().lower()
        if source == "agent_delegate_tool":
            return True
        delegation = metadata.get("delegation")
        return isinstance(delegation, dict)

    @staticmethod
    def _build_effective_filter_params(request: ConversationTurnRequest) -> dict[str, Any] | None:
        merged: dict[str, Any] = {}
        if isinstance(request.filter_params, dict):
            merged.update(request.filter_params)

        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        if metadata:
            identity_keys = (
                "source",
                "delegation",
                "actor",
                "input_type",
                "voice_mode",
                "platform",
                "user_id",
                "username",
                "display_name",
                "session_key",
                "channel_id",
                "chat_id",
                "thread_id",
                "message_id",
                "is_mention",
                "is_reply",
            )
            request_identity: dict[str, Any] = {}
            for key in identity_keys:
                value = metadata.get(key)
                if value in (None, ""):
                    continue
                request_identity[key] = value

            input_type = str(getattr(request, "input_type", "") or "").strip()
            if input_type and "input_type" not in request_identity:
                request_identity["input_type"] = input_type
            if request_identity:
                merged.setdefault("request_metadata", request_identity)

        return merged or None

    @staticmethod
    def _capture_request_filter_snapshots(request: ConversationTurnRequest, parsed_input: Any) -> dict[str, Any]:
        existing = request.filter_params if isinstance(request.filter_params, dict) else {}
        captured = dict(existing)
        captured.pop("skill_manifest_snapshot", None)
        captured.pop("skill_manifest_conflicts", None)
        for key in REQUEST_UTCP_MANUAL_FILTER_PARAM_KEYS:
            captured.pop(key, None)
        captured["_parsed_input"] = parsed_input
        captured.update(capture_request_skill_filter_params())
        captured.update(capture_request_utcp_manual_filter_params())
        return captured

    def _persist_request_attachments_with_urls(
        self,
        *,
        request_attachments: list[Any],
        attachment_handler: Any,
    ) -> list[Any]:
        from kait_os_main.schemas.conversation import Attachment

        return _persist_request_attachments_with_urls(
            request_attachments=request_attachments,
            attachment_handler=attachment_handler,
            attachment_factory=Attachment,
            log=logger,
        )

    async def _merge_inline_images_into_attachments(
        self,
        *,
        normalized_user_message: Any,
        request_attachments: list[Any],
        attachment_handler: Any,
    ) -> list[Any] | None:
        from kait_os_main.schemas.conversation import Attachment

        return await _merge_inline_images_into_request_attachments(
            normalized_user_message=normalized_user_message,
            request_attachments=request_attachments,
            attachment_handler=attachment_handler,
            attachment_factory=Attachment,
            log=logger,
        )

    def _promote_temporary_runtime_image_refs(
        self,
        *,
        normalized_user_message: Any,
        attachment_handler: Any,
    ) -> Any:
        return _promote_temporary_runtime_image_refs(
            normalized_user_message=normalized_user_message,
            attachment_handler=attachment_handler,
            log=logger,
        )

    async def _process_turn(
        self,
        request,
        background_tasks,
        attachment_handler,
        interrupt_mode: str = "cancel",
        execution_id: str | None = None,
    ):
        """실제 처리 로직"""
        logger.info(f"[ConversationService] 🚀 _process_turn started, execution_id={execution_id}")
        should_emit_session_initialized = request.session_id is None
        request, session_id, ai_instance, request_info = await self._run_in_phase_db_scope(
            "conversation.preflight", self._prepare_turn_runtime,
            request=request, execution_id=execution_id,
        )
        # 3️⃣ 도구 로딩
        await self._load_tools(request)
        # 4️⃣ 입력 처리 (core.input SSOT)
        input_data = await self.input_processor.detect_and_parse(request)
        detected_input_type = input_data["type"]
        normalized_user_message = input_data["user_message"]
        normalized_attachments = input_data["attachments"]
        parsed_input = input_data["parsed"]

        next_filter_params = self._capture_request_filter_snapshots(request, parsed_input)

        preloaded_executor_config = await self._get_executor_config()
        if preloaded_executor_config is not None:
            next_filter_params["_executor_config"] = preloaded_executor_config

        normalized_user_message = self._promote_temporary_runtime_image_refs(
            normalized_user_message=normalized_user_message,
            attachment_handler=attachment_handler,
        )

        request = request.model_copy(
            update={
                "input_type": detected_input_type,
                "user_message": normalized_user_message,
                "attachments": normalized_attachments,
                "filter_params": next_filter_params,
            }
        )

        # 4.5️⃣ attachment URL 영속화 (core.input SSOT)
        if request.attachments:
            persisted_attachments = self._persist_request_attachments_with_urls(
                request_attachments=list(request.attachments),
                attachment_handler=attachment_handler,
            )
            if persisted_attachments:
                request = request.model_copy(update={"attachments": persisted_attachments})
                logger.info("[ConversationService] 🔗 Processed %d attachments with URLs", len(persisted_attachments))

        # 4.9️⃣ 세션/사용자 메시지 선저장 (첫 이벤트 이전)
        persisted_request = await self._run_in_phase_db_scope(
            "conversation.turn_start", self._persist_turn_start,
            request, session_id, ai_instance, execution_id=execution_id,
        )
        if isinstance(persisted_request, ConversationTurnRequest):
            request = persisted_request
        if get_current_turn_runtime() is not None:
            record_canonical_turn_request(request)
        is_delegated_turn = self._is_delegated_turn_request(request)
        # ✅ Early session update: ensure session list is visible immediately on first turn
        if not request.world_session_id and not is_delegated_turn:
            try:
                session_payload = await self._run_in_phase_db_scope(
                    "conversation.session_update", self._build_session_update_payload, session_id,
                )
                if session_payload:
                    session_payload = self._annotate_session_update_payload(
                        payload=session_payload,
                        request=request,
                    )
                    yield sse.create_event(EventType.SESSION_UPDATED, session_payload)
                    await self._publish_session_updated_global(session_payload)
            except Exception as e:
                logger.debug(f"[ConversationService] Early session_updated failed: {e}")
        logger.info(f"Detected input type: {detected_input_type}")
        # 5️⃣ 초기 이벤트 전송
        if should_emit_session_initialized:
            yield sse.session_initialized(str(session_id))
        async for stream_event in self._stream_orchestrator_events(
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            detected_input_type=detected_input_type,
            background_tasks=background_tasks,
            attachment_handler=attachment_handler,
            request_info=request_info,
            interrupt_mode=interrupt_mode,
            execution_id=execution_id,
        ):
            yield stream_event

    async def _prepare_turn_runtime(
        self,
        *,
        request: ConversationTurnRequest,
        execution_id: str | None,
    ) -> tuple[ConversationTurnRequest, UUID, Any, Any]:
        if request.world_session_id:
            session_id = request.session_id or uuid4()
        else:
            session_id = request.session_id or await self._resolve_personal_session_id(request)
        if request.session_id != session_id:
            request = request.model_copy(update={"session_id": session_id})
        request = self._ensure_request_actor_metadata(request)
        request = self._attach_admitted_execution_identity(
            request,
            execution_id=execution_id,
        )
        self._target_session_id = request.world_session_id or session_id
        self._current_assistant_message_id = None
        ensure_assistant_boundary = getattr(self, "_ensure_assistant_boundary_id", None)
        if callable(ensure_assistant_boundary):
            ensure_assistant_boundary()
        elif getattr(self, "_assistant_boundary_id", None) is None:
            rotate_assistant_boundary = getattr(self, "_rotate_assistant_boundary_id", None)
            if callable(rotate_assistant_boundary):
                rotate_assistant_boundary()
        self._observed_input_boundary_execution_id = None
        self._observed_input_boundary_seq = 0
        self._current_request_input_data = None
        self._assistant_durable_boundary_reset_applied = False
        self._terminal_persisted = False
        self._terminal_transition_commit_owned = False
        ai_instance = await self._validate_ai_instance(request.ai_instance_id)
        if self.db is None:
            raise RuntimeError("Conversation storage admission requires a phase-scoped database session")
        if self._user_uuid is None:
            if request.world_session_id:
                raise WorldSessionBindingError("user_not_participant")
            raise PersonalSessionBindingError("owner_mismatch")

        if request.world_session_id:
            try:
                await require_world_session_binding(
                    self.db,
                    world_session_id=request.world_session_id,
                    user_id=self._user_uuid,
                    ai_instance_id=request.ai_instance_id,
                )
            except WorldSessionBindingError as exc:
                logger.warning(
                    "[ConversationService] World-session admission denied: reason=%s session=%s user=%s ai=%s",
                    exc.reason,
                    request.world_session_id,
                    self._user_uuid,
                    request.ai_instance_id,
                )
                raise
            record_turn_storage_admission(
                storage_kind="world",
                storage_id=request.world_session_id,
                user_id=self._user_uuid,
                ai_instance_id=request.ai_instance_id,
            )
        else:
            try:
                await require_personal_session_binding(
                    self.db,
                    session_id=session_id,
                    user_id=self._user_uuid,
                    ai_instance_id=request.ai_instance_id,
                    allow_create=True,
                )
            except PersonalSessionBindingError as exc:
                logger.warning(
                    "[ConversationService] Personal-session admission denied: reason=%s session=%s user=%s ai=%s",
                    exc.reason,
                    session_id,
                    self._user_uuid,
                    request.ai_instance_id,
                )
                raise
            record_turn_storage_admission(
                storage_kind="personal",
                storage_id=session_id,
                user_id=self._user_uuid,
                ai_instance_id=request.ai_instance_id,
            )

            await self._capture_goal_publication_preflight(
                request=request,
                session_id=session_id,
            )
        request_info = await self._init_request_tracking(request, ai_instance)
        record_current_request_info(request_info)
        session_type = "world" if request.world_session_id else "personal"
        target_session_id = request.world_session_id or session_id
        logger.info(f"[ConversationService] Prepared {session_type} session target: {target_session_id}")
        return request, session_id, ai_instance, request_info


class ConversationOrchestrationMixin(
    ConversationOrchestrationRequestMixin,
    ConversationOrchestrationStreamMixin,
):
    """퍼블릭 facade mixin: 요청 전처리/조율 + 스트림 런타임 조합."""

    pass
