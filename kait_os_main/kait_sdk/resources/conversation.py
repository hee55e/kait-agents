"""
Conversation Resource

API wrapper for conversation/chat operations.
"""

from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from pydantic import JsonValue

from kait_os_main.kait_sdk.models import (
    AIInstance,
    ChatMessage,
    ChatMessageUpdate,
    ChatSession,
    ChatSessionListResponse,
    ChatSessionUpdate,
    ConversationTokenPreviewRequest,
    ConversationTokenPreviewResponse,
    ConversationTurnRequest,
    ConversationTurnResponse,
    ManualSessionCompactionRequest,
    SaveInterruptedMessageRequest,
    SessionCompactionResponse,
    SSEEvent,
    VoiceObservationRequest,
    VoiceObservationResponse,
    VoicePlaybackAckRequest,
    VoicePlaybackAckResponse,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


def _format_chat_final_response(final_response: Any) -> str:
    if isinstance(final_response, str):
        return final_response
    if isinstance(final_response, dict):
        for key in ("text", "content", "final_response", "output"):
            value = final_response.get(key)
            if isinstance(value, str):
                return value
        return str(final_response)
    if isinstance(final_response, list):
        text_parts: list[str] = []
        for part in final_response:
            if isinstance(part, str):
                text_parts.append(part)
            elif isinstance(part, dict):
                for key in ("text", "content"):
                    value = part.get(key)
                    if isinstance(value, str):
                        text_parts.append(value)
                        break
        return "".join(text_parts) if text_parts else str(final_response)
    return str(final_response)


class ConversationResource(BaseResource):
    """
    Conversation API operations.

    Handles chat interactions, streaming responses, and conversation history.
    """

    async def chat(
        self,
        ai_instance_id: UUID,
        message: str,
        session_id: UUID | None = None,
        **kwargs,
    ) -> ConversationTurnResponse:
        """
        Non-streaming chat (collects full response).

        Args:
            ai_instance_id: AI instance ID
            message: User message
            session_id: Optional session ID
            **kwargs: Additional parameters (attachments, metadata, etc.)

        Returns:
            ConversationTurnResponse

        Example:
            >>> response = await client.conversation.chat(
            ...     ai_instance_id=ai_id,
            ...     message="Hello, how are you?"
            ... )
            >>> print(response.ai_message)
        """
        # Collect streaming response
        final_content = ""
        final_session_id = session_id

        async for event in self.stream(
            ai_instance_id=ai_instance_id,
            message=message,
            session_id=session_id,
            **kwargs,
        ):
            if event.event == "session_initialized":
                event_session_id = event.data.get("session_id")
                if event_session_id:
                    final_session_id = UUID(event_session_id) if isinstance(event_session_id, str) else event_session_id

            elif event.event == "pipeline_complete" or (
                event.event == "pipeline_status_update"
                and isinstance(event.data.get("status"), str)
                and event.data.get("status", "").strip().lower() == "idle"
            ):
                if "final_response" in event.data and event.data.get("final_response") is not None:
                    final_content = _format_chat_final_response(event.data.get("final_response"))

        if final_session_id is None:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException(
                status_code=500,
                detail="Server did not return session_id",
            )

        return ConversationTurnResponse(
            session_id=final_session_id,
            ai_message=final_content,
        )

    async def stream(
        self,
        ai_instance_id: UUID,
        message: str,
        session_id: UUID | None = None,
        transport: str = "sse",
        **kwargs,
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Streaming chat.

        Args:
            ai_instance_id: AI instance ID
            message: User message
            session_id: Optional session ID
            transport: Transport protocol ("sse" or "websocket")
            **kwargs: Additional parameters

        Yields:
            SSEEvent: Streaming events

        Example:
            >>> async for event in client.conversation.stream(
            ...     ai_instance_id=ai_id,
            ...     message="Tell me a story"
            ... ):
            ...     if event.event == "llm_token":
            ...         print(event.data["token"], end="", flush=True)
        """
        if transport == "websocket":
            from kait_os_main.kait_sdk.websocket_streaming import WebSocketConversationClient

            token = self._auth.get_token()
            async with WebSocketConversationClient(self._base_url, token) as ws_client:
                async for event in ws_client.stream_conversation(
                    ai_instance_id=ai_instance_id, message=message, session_id=session_id, **kwargs
                ):
                    yield event
        else:
            # SSE streaming
            from kait_os_main.kait_sdk.streaming import parse_sse_stream

            request_data = ConversationTurnRequest(
                ai_instance_id=ai_instance_id,
                user_message=message,
                session_id=session_id,
                **kwargs,
            )

            headers = await self._auth.get_headers()

            async with self._http_client.stream(
                "POST",
                f"{self._base_url}/api/v1/conversation/stream",
                json=request_data.model_dump(mode="json", exclude_none=True),
                headers=headers,
            ) as response:
                if response.status_code >= 400:
                    from kait_os_main.kait_sdk.exceptions import KAITAPIException

                    raise KAITAPIException.from_response(response)

                async for event in parse_sse_stream(response):
                    yield event

    async def preview_tokens(
        self,
        request: ConversationTokenPreviewRequest,
    ) -> ConversationTokenPreviewResponse:
        """Estimate tokens for an unsent conversation composer payload."""
        response = await self._request(
            "POST",
            "/api/v1/conversation/token-preview",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return ConversationTokenPreviewResponse(**response)

    async def get_history(self, session_id: UUID) -> list[ChatMessage]:
        """
        Get conversation history.

        Args:
            session_id: Session ID

        Returns:
            List of ChatMessage

        Example:
            >>> history = await client.conversation.get_history(session_id)
            >>> for msg in history:
            ...     print(f"{msg.role}: {msg.content}")
        """
        response = await self._request("GET", f"/api/v1/conversation/history/{session_id}")
        return [ChatMessage(**item) for item in response]

    async def read_message_long_input(
        self,
        message_id: UUID,
        *,
        offset: int = 0,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """Read a bounded range from a durable message-bound long input."""
        params: dict[str, int] = {"offset": offset}
        if max_chars is not None:
            params["max_chars"] = max_chars
        return await self._request(
            "GET",
            f"/api/v1/conversation/messages/{message_id}/long-input",
            params=params,
        )

    async def get_history_page_before(
        self,
        session_id: UUID,
        before_message_order: int,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """
        Load a bounded page of messages older than a durable message_order cursor.
        """
        params: dict[str, Any] = {"before_message_order": before_message_order}
        if limit is not None:
            params["limit"] = limit
        return await self._request(
            "GET",
            f"/api/v1/conversation/history/{session_id}/page-before",
            params=params,
        )

    async def get_token_ledger_history(self, session_id: UUID, limit: int = 200) -> dict[str, Any]:
        """
        Get token-ledger history for a conversation session.

        Args:
            session_id: Session ID
            limit: Max ledger entries

        Returns:
            Token-ledger history payload
        """
        return await self._request(
            "GET",
            f"/api/v1/conversation/history/{session_id}/token-ledger",
            params={"limit": limit},
        )

    async def list_accessible_ai_instances(self) -> list[AIInstance]:
        """현재 인증 컨텍스트로 접근 가능한 AI 인스턴스 목록 조회."""
        response = await self._request("GET", "/api/v1/conversation/ai-instances")
        if not isinstance(response, list):
            return []
        instances: list[AIInstance] = []
        for item in response:
            if not isinstance(item, dict):
                continue
            try:
                instances.append(AIInstance.model_validate(item))
            except Exception:
                continue
        return instances

    async def issue_session_seed(self, ttl_seconds: int | None = None) -> dict[str, Any]:
        """대화 시작용 session-seed 발급."""
        params: dict[str, Any] = {}
        if ttl_seconds is not None:
            params["ttl_seconds"] = ttl_seconds
        return await self._request("POST", "/api/v1/conversation/session-seed", params=params or None)

    async def list_sessions(
        self,
        ai_instance_id: UUID,
        *,
        limit: int | None = None,
        days_back: int | None = None,
        offset: int | None = None,
    ) -> ChatSessionListResponse:
        """특정 AI 인스턴스의 세션 목록 조회."""
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = limit
        if days_back is not None:
            params["days_back"] = days_back
        if offset is not None:
            params["offset"] = offset
        response = await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{ai_instance_id}",
            params=params or None,
        )
        if isinstance(response, dict):
            return ChatSessionListResponse(**response)
        return ChatSessionListResponse(ai_instance_id=ai_instance_id)

    async def save_interrupted(
        self,
        request: SaveInterruptedMessageRequest,
    ) -> dict[str, Any]:
        """
        Save interrupted conversation (user pressed ESC/Stop).

        Args:
            request: Interrupted message data

        Returns:
            Save result

        Example:
            >>> from kait_os_main.kait_sdk.models import SaveInterruptedMessageRequest
            >>> result = await client.conversation.save_interrupted(
            ...     SaveInterruptedMessageRequest(
            ...         session_id=session_id,
            ...         content="Partial AI response...",
            ...         ai_instance_id=ai_id
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/conversation/messages/save-interrupted",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return response

    async def resolve_voice_playback_ack(
        self,
        request: VoicePlaybackAckRequest,
    ) -> VoicePlaybackAckResponse:
        """
        Resolve voice playback ACK with server-side segment state.
        """
        response = await self._request(
            "POST",
            "/api/v1/conversation/voice/playback-ack",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return VoicePlaybackAckResponse(**response)

    async def test_stt(
        self,
        filename: str,
        audio: bytes,
        *,
        stt_engine: str = "generic",
        stt_api_key: str | None = None,
        stt_base_url: str | None = None,
        stt_model: str | None = None,
    ) -> dict[str, Any]:
        """
        Test STT transcription with raw audio bytes.

        Args:
            filename: Audio filename (extension is used as hint)
            audio: Audio bytes
            stt_engine: STT provider engine
            stt_api_key: Optional STT API key override
            stt_base_url: Optional STT base URL override
            stt_model: Optional STT model override

        Returns:
            STT transcription payload
        """
        data: dict[str, Any] = {"stt_engine": stt_engine}
        if stt_api_key is not None:
            data["stt_api_key"] = stt_api_key
        if stt_base_url is not None:
            data["stt_base_url"] = stt_base_url
        if stt_model is not None:
            data["stt_model"] = stt_model
        files = {"audio": (filename, audio, "application/octet-stream")}
        return await self._request(
            "POST",
            "/api/v1/conversation/test-stt",
            data=data,
            files=files,
        )

    async def upload_attachment(
        self,
        filename: str,
        content: bytes,
        *,
        session_id: UUID | None = None,
        temporary: bool = True,
        mime_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        """
        Pre-upload a conversation attachment for later turn submission.
        """
        data: dict[str, Any] = {"temporary": str(temporary).lower()}
        if session_id is not None:
            data["session_id"] = str(session_id)
        files = {"file": (filename, content, mime_type)}
        return await self._request(
            "POST",
            "/api/v1/conversation/attachments/upload",
            data=data,
            files=files,
        )

    async def get_voice_slo_summary(self, window: int = 50, session_id: UUID | None = None) -> dict[str, Any]:
        """
        Get voice SLO summary over recent voice turns.

        Args:
            window: Number of recent turns
            session_id: Optional session filter

        Returns:
            Voice SLO summary payload
        """
        params: dict[str, Any] = {"window": window}
        if session_id is not None:
            params["session_id"] = str(session_id)
        return await self._request("GET", "/api/v1/conversation/voice/slo", params=params)

    async def record_voice_observation(
        self,
        request: VoiceObservationRequest,
    ) -> VoiceObservationResponse:
        """Record one content-free browser voice playback observation."""
        response = await self._request(
            "POST",
            "/api/v1/conversation/voice/observation",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return VoiceObservationResponse(**response)

    async def update_session(
        self,
        session_id: UUID,
        updates: ChatSessionUpdate,
    ) -> ChatSession:
        """
        Update session metadata.

        Args:
            session_id: Session ID
            updates: Update data

        Returns:
            Updated ChatSession
        """
        response = await self._request(
            "PUT",
            f"/api/v1/conversation/sessions/{session_id}",
            json=updates.model_dump(exclude_none=True),
        )
        return ChatSession(**response)

    async def get_session_runtime(self, session_id: UUID) -> dict[str, Any]:
        """
        Get the current server-side runtime state for a conversation session.

        Args:
            session_id: Session ID

        Returns:
            Runtime status payload for the session
        """
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/runtime",
        )

    async def get_session_tool_authorization(self, session_id: UUID) -> dict[str, JsonValue]:
        """Read the session-scoped tool authorization document."""
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/tool-authorization",
        )

    async def update_session_tool_authorization(
        self,
        session_id: UUID,
        *,
        expected_revision: int,
        rules: list[dict[str, str | None]],
    ) -> dict[str, JsonValue]:
        """Replace session authorization rules using revision-based CAS."""
        return await self._request(
            "PUT",
            f"/api/v1/conversation/sessions/{session_id}/tool-authorization",
            json={"expected_revision": expected_revision, "rules": rules},
        )

    async def resolve_effective_session_tool_authorization(
        self,
        session_id: UUID,
        *,
        tool_name: str,
        action: str | None = None,
        connector_instance_id: UUID | str | None = None,
    ) -> dict[str, JsonValue]:
        """Resolve the effective user/session policy for one tool operation."""
        payload: dict[str, str] = {"tool_name": tool_name}
        if action is not None:
            payload["action"] = action
        if connector_instance_id is not None:
            payload["connector_instance_id"] = str(connector_instance_id)
        return await self._request(
            "POST",
            f"/api/v1/conversation/sessions/{session_id}/tool-authorization/effective",
            json=payload,
        )

    async def get_session_worker_activity(
        self,
        session_id: UUID,
        *,
        limit: int = 20,
        scan_limit: int = 200,
    ) -> dict[str, Any]:
        """
        Get delegated worker activity for a conversation session.
        """
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/activity/workers",
            params={"limit": limit, "scan_limit": scan_limit},
        )

    async def get_session_background_task_activity(
        self,
        session_id: UUID,
        *,
        task_ids: list[str],
    ) -> dict[str, str]:
        """Resolve pending detached background-task ACKs against terminal journal facts."""
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/activity/background-tasks",
            params={"task_id": list(task_ids)},
        )

    async def get_session_planning_projection(self, session_id: UUID) -> dict[str, Any]:
        """
        Get the session-scoped live planning read-model.
        """
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/planning",
        )

    async def get_session_collaboration(
        self,
        session_id: UUID,
        *,
        history_limit: int | None = None,
        activity_limit: int | None = None,
        worker_limit: int | None = None,
        worker_scan_limit: int | None = None,
    ) -> dict[str, Any]:
        """Return the authenticated session-scoped collaboration read model."""
        params = {
            name: value
            for name, value in {
                "history_limit": history_limit,
                "activity_limit": activity_limit,
                "worker_limit": worker_limit,
                "worker_scan_limit": worker_scan_limit,
            }.items()
            if value is not None
        }
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/collaboration",
            params=params or None,
        )

    async def get_session_observed_actors(
        self,
        session_id: UUID,
        *,
        scan_limit: int | None = None,
    ) -> dict[str, Any]:
        """Return bounded, durable observations of external session actors."""
        params = {"scan_limit": scan_limit} if scan_limit is not None else None
        return await self._request(
            "GET",
            f"/api/v1/conversation/sessions/{session_id}/activity/actors",
            params=params,
        )

    async def update_session_goal_lifecycle(
        self,
        session_id: UUID,
        action: str,
        *,
        goal_id: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """
        Mutate the session active-goal lifecycle through the scoped planning owner.
        """
        payload: dict[str, Any] = {"action": action}
        if goal_id is not None:
            payload["goal_id"] = goal_id
        if notes is not None:
            payload["notes"] = notes
        return await self._request(
            "POST",
            f"/api/v1/conversation/sessions/{session_id}/goal",
            json=payload,
        )

    async def interrupt_session(self, session_id: UUID) -> dict[str, Any]:
        """
        Interrupt the active execution mapped to a conversation session.

        Args:
            session_id: Session ID

        Returns:
            Interrupt result payload
        """
        return await self._request(
            "POST",
            f"/api/v1/conversation/sessions/{session_id}/interrupt",
        )

    async def compact_session(
        self,
        session_id: UUID,
        request: ManualSessionCompactionRequest,
    ) -> SessionCompactionResponse:
        """
        Compact a conversation session into a summary boundary.

        Args:
            session_id: Session ID
            request: Manual compaction request

        Returns:
            SessionCompactionResponse
        """
        response = await self._request(
            "POST",
            f"/api/v1/conversation/sessions/{session_id}/compact",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return SessionCompactionResponse(**response)

    async def delete_history(self, session_id: UUID) -> dict[str, Any]:
        """
        Delete entire conversation history for a session.

        Args:
            session_id: Session ID

        Returns:
            Deletion result

        Example:
            >>> result = await client.conversation.delete_history(session_id)
            >>> print(f"Deleted {result['deleted']} messages")
        """
        response = await self._request("DELETE", f"/api/v1/conversation/history/{session_id}")
        return response

    async def update_message(
        self,
        message_id: UUID,
        update: ChatMessageUpdate,
    ) -> dict[str, bool]:
        """
        Update message content.

        Args:
            message_id: Message ID
            update: Update data with new content

        Returns:
            Update result

        Example:
            >>> from kait_os_main.kait_sdk.models import ChatMessageUpdate
            >>> result = await client.conversation.update_message(
            ...     message_id=msg_id,
            ...     update=ChatMessageUpdate(content="Updated content")
            ... )
        """
        response = await self._request(
            "PUT",
            f"/api/v1/conversation/messages/{message_id}",
            json=update.model_dump(exclude_none=True),
        )
        return response

    async def delete_message(self, message_id: UUID) -> dict[str, Any]:
        """
        Delete a single message.

        Args:
            message_id: Message ID to delete

        Returns:
            Deletion result with 'deleted' boolean and 'reason' if failed

        Example:
            >>> result = await client.conversation.delete_message(message_id)
            >>> if result['deleted']:
            ...     print("Message deleted successfully")
        """
        response = await self._request("DELETE", f"/api/v1/conversation/messages/{message_id}")
        return response

    async def delete_turn(self, message_id: UUID) -> dict[str, Any]:
        """
        Delete conversation turn (user message + AI response pair).

        Args:
            message_id: Either the user or AI message ID in the turn

        Returns:
            Deletion result

        Example:
            >>> result = await client.conversation.delete_turn(message_id)
            >>> print(f"Deleted: {result['deleted']}")
        """
        response = await self._request("DELETE", f"/api/v1/conversation/turn/{message_id}")
        return response

    async def resume_from_checkpoint(
        self,
        checkpoint_id: str,
        approved: bool,
        execution_id: str | None = None,
        user_response: str | None = None,
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Resume execution from a checkpoint (Human-in-the-loop).

        Args:
            checkpoint_id: Checkpoint ID to resume from
            approved: Whether the decision is approved
            execution_id: Optional execution ID
            user_response: Optional user response text

        Yields:
            SSEEvent: Streaming events from resumed execution

        Example:
            >>> async for event in client.conversation.resume_from_checkpoint(
            ...     checkpoint_id="checkpoint-123",
            ...     approved=True
            ... ):
            ...     if event.event == "llm_token":
            ...         print(event.data["token"], end="")
        """
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        request_data = {
            "checkpoint_id": checkpoint_id,
            "approved": approved,
        }
        if execution_id:
            request_data["execution_id"] = execution_id
        if user_response:
            request_data["user_response"] = user_response

        headers = await self._auth.get_headers()

        async with self._http_client.stream(
            "POST",
            f"{self._base_url}/api/v1/conversation/resume",
            json=request_data,
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                yield event

    async def resolve_hitl_decision(
        self,
        execution_id: str,
        checkpoint_id: str,
        approved: bool,
        user_response: str | None = None,
    ) -> dict[str, Any]:
        """
        Resolve Human-in-the-loop (HITL) decision.

        Args:
            execution_id: Execution ID
            checkpoint_id: Checkpoint ID
            approved: Whether the decision is approved
            user_response: Optional user response

        Returns:
            Resolution result

        Example:
            >>> result = await client.conversation.resolve_hitl_decision(
            ...     execution_id="exec-123",
            ...     checkpoint_id="checkpoint-123",
            ...     approved=True
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/conversation/hitl/resolve",
            json={
                "execution_id": execution_id,
                "checkpoint_id": checkpoint_id,
                "approved": approved,
                "user_response": user_response,
            },
        )
        return response

    async def get_ai_instance_sessions(self, ai_instance_id: UUID) -> ChatSessionListResponse:
        """
        Get all sessions for a specific AI instance.

        Args:
            ai_instance_id: AI instance ID

        Returns:
            ChatSessionListResponse

        Example:
            >>> response = await client.conversation.get_ai_instance_sessions(ai_instance_id)
            >>> for session in response.sessions:
            ...     print(f"Session {session.session_id}: {session.name}")
        """
        return await self.list_sessions(ai_instance_id)
