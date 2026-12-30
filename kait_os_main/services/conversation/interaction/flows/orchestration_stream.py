from __future__ import annotations
import contextlib
import logging
from typing import Any
from uuid import UUID
from kait_os_main.core.common.events import (
    build_tool_lifecycle_state,
    ensure_stream_event_identity as _ensure_stream_event_identity_ssot,
    normalize_stream_event_contract as _normalize_stream_event_contract_ssot,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    MESSENGER_DELIVERY_PIPELINE_KEY,
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
    SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY,
)
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    resolve_non_terminal_route,
)
from kait_os_main.services.conversation.orchestrator_event_loop import iterate_processed_orchestrator_events
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.utils.json_utils import clone_json_value

# Literals, not imports: this ingress is the ordinary chat path too, so it
# must be able to recognize a worker turn before loading any worker module.
_SUBAGENT_WORKER_PIPELINE_KEY = "subagent_worker"
_SUBAGENT_FORK_SNAPSHOT_INPUT_KEY = "parent_session_snapshot"
_SUBAGENT_ROOT_SESSION_INPUT_KEY = "subagent_root_session_id"
from .orchestration_stream_consumption import consume_orchestrator_stream_items as _consume_orchestrator_stream_items_impl
from .orchestration_stream_helpers import (
    call_async_with_optional_kwargs as _call_async_with_optional_kwargs,
    iterate_orchestrator_items_with_idle_heartbeat as _iterate_orchestrator_items_with_idle_heartbeat_impl,
    iterate_async_with_optional_kwargs as _iterate_async_with_optional_kwargs,
    push_owner_scoped_viewport_segments as _push_owner_scoped_viewport_segments_impl,
    route_non_terminal_processed_event as _route_non_terminal_processed_event_impl,
)
from .orchestration_stream_terminal import (
    handle_terminal_stream_event as _handle_terminal_stream_event_impl,
)

logger = logging.getLogger(__name__)
_STREAM_IDLE_POLL_SEC = 15.0
class ConversationOrchestrationStreamMixin:
    # Contract anchor for interrupted-stream normalization path:
    # except Exception as stream_exc:
    # async with HandlerFactory.create_attachment_handler(
    def _iterate_orchestrator_items_with_idle_heartbeat(
        self,
        *,
        event_iterator,
        execution_id: str | None,
    ):
        return _iterate_orchestrator_items_with_idle_heartbeat_impl(
            event_iterator=event_iterator,
            execution_id=execution_id,
            stream_idle_heartbeat_sec=_STREAM_IDLE_POLL_SEC,
        )

    async def _stream_orchestrator_events(
        self,
        *,
        request: ConversationTurnRequest,
        ai_instance,
        session_id: UUID,
        detected_input_type: str,
        background_tasks,
        attachment_handler,
        request_info,
        interrupt_mode: str,
        execution_id: str | None,
    ):
        def _event_iterator_factory(**kwargs):
            return iterate_processed_orchestrator_events(**kwargs)

        def _capture_segments(processed):
            return self._capture_cognitive_segments_update(processed)

        async def _handle_terminal(**kwargs):
            async for routed in self._handle_terminal_stream_event(**kwargs):
                yield routed

        def _route_non_terminal(**kwargs):
            return self._route_non_terminal_processed_event(**kwargs)

        item_iterator, tool_lifecycle_state = await _call_async_with_optional_kwargs(
            self._build_orchestrator_event_iterator,
            required_kwargs={
                "request": request,
                "session_id": session_id,
                "detected_input_type": detected_input_type,
                "attachment_handler": attachment_handler,
                "execution_id": execution_id,
                "interrupt_mode": interrupt_mode,
            },
            optional_kwargs={
                "event_iterator_factory": _event_iterator_factory,
            },
            optional_kw_names=("event_iterator_factory",),
        )
        async for routed_event in _iterate_async_with_optional_kwargs(
            self._consume_orchestrator_stream_items,
            required_kwargs={
                "item_iterator": item_iterator,
                "request": request,
                "ai_instance": ai_instance,
                "session_id": session_id,
                "background_tasks": background_tasks,
                "request_info": request_info,
                "interrupt_mode": interrupt_mode,
                "attachment_handler": attachment_handler,
                "tool_lifecycle_state": tool_lifecycle_state,
            },
            optional_kwargs={
                "capture_cognitive_segments_update": _capture_segments,
                "handle_terminal_stream_event": _handle_terminal,
                "route_non_terminal_processed_event": _route_non_terminal,
            },
            optional_kw_names=(
                "capture_cognitive_segments_update",
                "handle_terminal_stream_event",
                "route_non_terminal_processed_event",
            ),
        ):
            yield routed_event

    async def _load_session_execution_override_for_turn(
        self,
        *,
        session_id: UUID | None,
    ) -> dict[str, Any] | None:
        """Read the durable session override for this turn's server-owned state.

        A session with no stored override (or an unmaterialized draft seed)
        inherits the processor default, so this returns ``None``.
        """

        user_id = getattr(self, "_user_uuid", None)
        if session_id is None or user_id is None:
            return None
        from kait_os_main.crud.chat.crud_session_execution_override import (
            load_owned_session_execution_override_document,
        )

        async def _load() -> dict[str, Any]:
            return await load_owned_session_execution_override_document(
                self.db,
                session_id=session_id,
                user_id=user_id,
            )

        try:
            document = await self._run_in_phase_db_scope(
                "conversation.session_execution_override",
                _load,
            )
        except Exception as exc:
            logger.warning(
                "[ConversationStream] session execution override unavailable: %s",
                type(exc).__name__,
            )
            return None
        override = {
            key: document.get(key)
            for key in ("model_id", "effort", "approval_mode")
            if document.get(key)
        }
        return override or None

    async def _build_orchestrator_event_iterator(
        self,
        *,
        request: ConversationTurnRequest,
        session_id: UUID,
        detected_input_type: str,
        attachment_handler,
        execution_id: str | None,
        interrupt_mode: str,
        event_iterator_factory=iterate_processed_orchestrator_events,
    ):
        orchestrator = await OrchestratorManager.get_orchestrator(ai_instance_id=request.ai_instance_id, user=self.user)
        self.stream_handler.reset()
        effective_filter_params = self._build_effective_filter_params(request)
        model_user_input = request.user_message
        if not request.world_session_id and getattr(self, "_user_uuid", None):
            from kait_os_main.core.common.content import extract_text
            from kait_os_main.services.conversation.result_delivery import (
                append_result_context,
                has_result_reference,
                resolve_result_context,
            )

            if has_result_reference(request.user_message):
                async def _load_selected_results():
                    return await resolve_result_context(
                        self.db, user_id=self._user_uuid, ai_instance_id=request.ai_instance_id,
                        session_id=session_id, text=extract_text(request.user_message),
                    )

                selected_results = await self._run_in_phase_db_scope(
                    "conversation.result_followup", _load_selected_results,
                )
                if selected_results:
                    model_user_input = append_result_context(model_user_input, selected_results)
        request_input_data = {
            "ai_instance_id": str(request.ai_instance_id),
            "session_id": str(session_id) if session_id else None,
            "world_session_id": str(request.world_session_id) if request.world_session_id else None,
            "user_message": request.user_message,
            "input_type": detected_input_type,
            "attachments": request.attachments,
            "metadata": request.metadata if isinstance(request.metadata, dict) else {},
            "interrupt_mode": interrupt_mode,
            "recursion_occurrence_receipts": [],
        }
        server_owned_pipeline_state: dict[str, Any] = {}
        messenger_delivery_contract = getattr(self, "_messenger_delivery_contract", None)
        if isinstance(messenger_delivery_contract, dict):
            server_owned_pipeline_state[MESSENGER_DELIVERY_PIPELINE_KEY] = clone_json_value(
                messenger_delivery_contract
            )
        finalized_owner_input_boundary = getattr(self, "_finalized_owner_input_boundary", None)
        if isinstance(finalized_owner_input_boundary, dict):
            from kait_os_main.services.execution.owner_input_attestation import (
                OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
                build_finalized_owner_input_boundary,
            )

            server_owned_pipeline_state[OWNER_INPUT_ATTESTATION_PIPELINE_KEY] = (
                build_finalized_owner_input_boundary(finalized_owner_input_boundary)
            )
        # Subagent worker turn: the frozen contract must reach the processor node
        # (which projects it into pipeline_state), and the forked parent snapshot
        # must reach the execution input the worker adapter reads. Key presence
        # is checked before any worker module is touched, so an ordinary chat
        # turn never loads worker code here.
        subagent_worker_runtime = getattr(self, "_subagent_worker_runtime", None)
        if isinstance(subagent_worker_runtime, dict) and subagent_worker_runtime.get(
            _SUBAGENT_WORKER_PIPELINE_KEY
        ):
            server_owned_pipeline_state[_SUBAGENT_WORKER_PIPELINE_KEY] = clone_json_value(
                subagent_worker_runtime[_SUBAGENT_WORKER_PIPELINE_KEY]
            )
            for carried_key in (
                _SUBAGENT_FORK_SNAPSHOT_INPUT_KEY,
                _SUBAGENT_ROOT_SESSION_INPUT_KEY,
            ):
                carried = subagent_worker_runtime.get(carried_key)
                if carried is not None:
                    request_input_data[carried_key] = clone_json_value(carried)
        execution_config_overrides = getattr(self, "_execution_config_overrides", None)
        if isinstance(execution_config_overrides, dict) and execution_config_overrides:
            server_owned_pipeline_state["execution_config_overrides"] = clone_json_value(
                execution_config_overrides
            )
        # Per-session execution override (model connection id, reasoning effort,
        # approval mode): read from the durable session document at turn start.
        # Only the opaque model_id travels; the connection is resolved again at
        # LLM setup time and never persisted here.
        session_execution_override = await self._load_session_execution_override_for_turn(
            session_id=session_id,
        )
        if session_execution_override:
            server_owned_pipeline_state[SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY] = (
                clone_json_value(session_execution_override)
            )
        if server_owned_pipeline_state:
            request_input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = (
                server_owned_pipeline_state
            )
        resolved_turn_id = str(getattr(self, "_current_turn_id", None) or "").strip()
        if resolved_turn_id:
            request_input_data["turn_id"] = resolved_turn_id

        pending_user_message = getattr(self, "_pending_user_message", None)
        self._current_request_input_data = request_input_data

        if isinstance(pending_user_message, dict):
            pending_message_id = pending_user_message.get("message_id")
            if pending_message_id:
                request_input_data["current_turn_user_message_id"] = str(pending_message_id)
                message_timestamp = pending_user_message.get("message_timestamp")
                if isinstance(message_timestamp, str):
                    request_input_data["current_turn_user_message_timestamp"] = message_timestamp
        unit_of_work = getattr(self, "unit_of_work", None)
        stream_events = orchestrator.stream_turn(
            db=None if unit_of_work is not None else self.db,
            unit_of_work=unit_of_work,
            ai_instance_id=request.ai_instance_id,
            session_id=session_id,
            user_input=model_user_input,
            attachments=request.attachments,
            input_type=detected_input_type,
            world_session_id=request.world_session_id,
            start_node_id=request.start_node_id,
            filter_params=effective_filter_params,
            execution_id=execution_id,
            request_input_data=request_input_data,
        )
        event_iterator = event_iterator_factory(
            stream_events=stream_events,
            process_event=lambda event_data: self.stream_handler.process_event(event_data, attachment_handler),
            log=logger,
        ).__aiter__()
        item_iterator = self._iterate_orchestrator_items_with_idle_heartbeat(
            event_iterator=event_iterator,
            execution_id=execution_id,
        ).__aiter__()
        return item_iterator, self._new_tool_lifecycle_state()

    async def _consume_orchestrator_stream_items(
        self,
        *,
        item_iterator,
        request: ConversationTurnRequest,
        ai_instance,
        session_id: UUID,
        background_tasks,
        request_info,
        interrupt_mode: str,
        attachment_handler,
        tool_lifecycle_state: dict[str, set[str]],
        capture_cognitive_segments_update,
        handle_terminal_stream_event,
        route_non_terminal_processed_event,
    ):
        close_item_iterator = getattr(item_iterator, "aclose", None)
        try:
            async for routed_event in _consume_orchestrator_stream_items_impl(
                self,
                item_iterator=item_iterator,
                request=request,
                ai_instance=ai_instance,
                session_id=session_id,
                background_tasks=background_tasks,
                request_info=request_info,
                interrupt_mode=interrupt_mode,
                attachment_handler=attachment_handler,
                tool_lifecycle_state=tool_lifecycle_state,
                capture_cognitive_segments_update=capture_cognitive_segments_update,
                handle_terminal_stream_event=handle_terminal_stream_event,
                route_non_terminal_processed_event=route_non_terminal_processed_event,
            ):
                yield routed_event
        finally:
            if callable(close_item_iterator):
                with contextlib.suppress(Exception):
                    await close_item_iterator()

    @staticmethod
    def _new_tool_lifecycle_state() -> dict[str, set[str]]:
        return build_tool_lifecycle_state()

    async def _push_owner_scoped_viewport_segments(
        self,
        *,
        request: ConversationTurnRequest,
        session_id: UUID,
        segments: list[dict[str, Any]],
    ) -> None:
        await _push_owner_scoped_viewport_segments_impl(
            self,
            request=request,
            session_id=session_id,
            segments=segments,
            logger=logger,
        )

    @classmethod
    def _normalize_stream_event_contract(
        cls,
        event_data: Any,
        tool_lifecycle_state: dict[str, set[str]],
    ) -> list[Any]:
        return _normalize_stream_event_contract_ssot(event_data, state=tool_lifecycle_state)

    async def _handle_terminal_stream_event(
        self,
        *,
        event_data: Any,
        processed: dict[str, Any],
        request: ConversationTurnRequest,
        ai_instance,
        session_id: UUID,
        background_tasks,
        request_info,
        interrupt_mode: str,
        latest_cognitive_segments: list[dict[str, Any]] | None,
        start_time: float,
    ):
        # Contract anchors: terminal flow delegates derive_terminal_event_state/
        # persist_terminal_event_outcome/should_emit_session_updated and
        # interrupted policy binding to the shared helper module.
        from .orchestration_stream_terminal import (
            derive_terminal_event_state,
            has_renderable_interrupted_progress,
            persist_terminal_event_outcome,
            resolve_interrupted_reason_policy,
            should_persist_interrupted,
            should_emit_session_updated,
        )

        _ = (
            derive_terminal_event_state,
            has_renderable_interrupted_progress,
            persist_terminal_event_outcome,
            resolve_interrupted_reason_policy,
            should_persist_interrupted,
            should_emit_session_updated,
        )
        async for routed_event in _handle_terminal_stream_event_impl(
            self,
            event_data=event_data,
            processed=processed,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            background_tasks=background_tasks,
            request_info=request_info,
            interrupt_mode=interrupt_mode,
            latest_cognitive_segments=latest_cognitive_segments,
            start_time=start_time,
            log=logger,
        ):
            yield routed_event

    def _route_non_terminal_processed_event(
        self,
        *,
        processed: dict[str, Any],
        request: ConversationTurnRequest,
    ) -> tuple[str | None, Any | None]:
        # Contract anchor: non-terminal routing remains owned by resolve_non_terminal_route().
        _ = resolve_non_terminal_route
        return _route_non_terminal_processed_event_impl(
            self,
            processed=processed,
            request=request,
            logger=logger,
        )
    @staticmethod
    def _ensure_stream_event_identity(event_data: Any) -> Any:
        return _ensure_stream_event_identity_ssot(event_data)
