"""
World Session Resource

API wrapper for World Session management.
Supports multi-user/AI collaborative sessions.
"""

import builtins
from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    MessageRecord,
    ParticipantAdd,
    ParticipantInfo,
    SessionHistoryMessage,
    WorldSession,
    WorldSessionCreate,
    WorldSessionUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class WorldSessionResource(BaseResource):
    """
    World Session API operations.

    Handles multi-user collaborative sessions, AI-to-AI communication,
    and session message history.
    """

    async def health_check(self) -> dict[str, Any]:
        """
        Check world-session router health.

        Returns:
            Health status payload
        """
        return await self._request("GET", "/api/v1/world-sessions/health")

    async def test_db(self) -> dict[str, Any]:
        """
        Check world-session database connectivity diagnostics.

        Returns:
            Database diagnostic payload
        """
        return await self._request("GET", "/api/v1/world-sessions/test-db")

    async def create(
        self,
        name: str,
        session_type: str = "private",
        description: str | None = None,
        session_id: UUID | None = None,
    ) -> WorldSession:
        """
        Create a new world session.

        Args:
            name: Session name
            session_type: Session type ("private", "public", "invite_only")
            description: Optional session description
            session_id: Optional custom session ID

        Returns:
            Created WorldSession

        Example:
            >>> session = await client.world_sessions.create(
            ...     name="Team Brainstorm",
            ...     session_type="private"
            ... )
        """
        request_data = WorldSessionCreate(
            name=name,
            session_type=session_type,
            description=description,
            session_id=session_id,
        )

        response = await self._request(
            "POST",
            "/api/v1/world-sessions",
            json=request_data.model_dump(mode="json", exclude_none=True),
        )

        return WorldSession(**response)

    async def list(
        self,
        skip: int = 0,
        limit: int = 100,
    ) -> list[WorldSession]:
        """
        List user's world sessions.

        Args:
            skip: Number of sessions to skip
            limit: Maximum sessions to return

        Returns:
            List of WorldSession objects
        """
        response = await self._request(
            "GET",
            "/api/v1/world-sessions",
            params={"skip": skip, "limit": limit},
        )

        return [WorldSession(**item) for item in response]

    async def get(self, session_id: UUID) -> WorldSession:
        """
        Get world session details.

        Args:
            session_id: Session ID

        Returns:
            WorldSession object
        """
        response = await self._request(
            "GET",
            f"/api/v1/world-sessions/{session_id}",
        )

        return WorldSession(**response)

    async def update(
        self,
        session_id: UUID,
        updates: WorldSessionUpdate,
    ) -> WorldSession:
        """
        Update world session metadata.

        Args:
            session_id: Session ID
            updates: Update data

        Returns:
            Updated WorldSession
        """
        response = await self._request(
            "PUT",
            f"/api/v1/world-sessions/{session_id}",
            json=updates.model_dump(mode="json", exclude_none=True),
        )

        return WorldSession(**response)

    async def delete(self, session_id: UUID) -> None:
        """
        Delete world session.

        Args:
            session_id: Session ID
        """
        await self._request(
            "DELETE",
            f"/api/v1/world-sessions/{session_id}",
        )

    async def add_participant(
        self,
        session_id: UUID,
        participant_id: UUID,
    ) -> ParticipantInfo:
        """
        Add AI participant to session.

        Note: Backend only supports /participants/ai endpoint.
        This adds an AI instance as a participant.

        Args:
            session_id: Session ID
            participant_id: AI instance ID

        Returns:
            ParticipantInfo object
        """
        request_data = ParticipantAdd(participant_id=participant_id)

        response = await self._request(
            "POST",
            f"/api/v1/world-sessions/{session_id}/participants/ai",
            json=request_data.model_dump(mode="json"),
        )

        return ParticipantInfo(**response)

    async def remove_participant(
        self,
        session_id: UUID,
        participant_id: UUID,
    ) -> None:
        """
        Remove participant from session.

        Args:
            session_id: Session ID
            participant_id: User/AI ID to remove
        """
        await self._request(
            "DELETE",
            f"/api/v1/world-sessions/{session_id}/participants/{participant_id}",
        )

    async def send_message(
        self,
        session_id: UUID,
        content: str,
        sender_id: UUID | None = None,
        sender_name: str | None = None,
        attachments: builtins.list[dict[str, Any]] | None = None,
    ) -> SessionHistoryMessage:
        """
        Send message to world session.

        Note: Backend endpoint is /message (singular), not /messages.

        Args:
            session_id: Session ID
            content: Message content
            sender_id: Optional sender ID (defaults to current user)
            sender_name: Optional sender display name
            attachments: Optional attachments

        Returns:
            SessionHistoryMessage object
        """
        request_data = MessageRecord(
            message_content=content,
            sender_id=sender_id,
            sender_name=sender_name,
            attachments=attachments,
        )

        response = await self._request(
            "POST",
            f"/api/v1/world-sessions/{session_id}/message",
            json=request_data.model_dump(mode="json", exclude_none=True),
        )

        return SessionHistoryMessage(**response)

    async def get_history(
        self,
        session_id: UUID,
        limit: int = 100,
    ) -> builtins.list[SessionHistoryMessage]:
        """
        Get full session history.

        Args:
            session_id: Session ID
            limit: Max history items

        Returns:
            List of SessionHistoryMessage
        """
        response = await self._request(
            "GET",
            f"/api/v1/world-sessions/{session_id}/history",
            params={"limit": limit},
        )

        return [SessionHistoryMessage(**item) for item in response]

    async def delete_message(
        self,
        session_id: UUID,
        message_id: UUID,
    ) -> dict[str, str]:
        """
        Delete a message from session history.

        Args:
            session_id: Session ID
            message_id: Message ID to delete

        Returns:
            Success message

        Example:
            >>> result = await client.world_sessions.delete_message(
            ...     session_id, message_id
            ... )
            >>> print(result["message"])
        """
        response = await self._request(
            "DELETE",
            f"/api/v1/world-sessions/{session_id}/messages/{message_id}",
        )
        return response

    async def edit_message(
        self,
        session_id: UUID,
        message_id: UUID,
        new_content: str,
    ) -> SessionHistoryMessage:
        """
        Edit an existing message in session history.

        Args:
            session_id: Session ID
            message_id: Message ID to edit
            new_content: New message content

        Returns:
            Updated SessionHistoryMessage

        Example:
            >>> edited = await client.world_sessions.edit_message(
            ...     session_id,
            ...     message_id,
            ...     "Updated message content"
            ... )
        """
        response = await self._request(
            "PUT",
            f"/api/v1/world-sessions/{session_id}/messages/{message_id}",
            json={"message_content": new_content},
        )
        return SessionHistoryMessage(**response)

    async def get_session_requests(
        self,
        session_id: UUID,
        include_completed: bool = False,
    ) -> dict[str, Any]:
        """
        Get all requests (AI invocations) in this session.

        This shows active and optionally completed AI requests,
        useful for monitoring concurrent AI activity.

        Args:
            session_id: Session ID
            include_completed: Include completed requests (default: False)

        Returns:
            Dict with active/completed requests

        Example:
            >>> requests = await client.world_sessions.get_session_requests(
            ...     session_id,
            ...     include_completed=True
            ... )
            >>> print(f"Active: {len(requests['active'])}")
            >>> print(f"Completed: {len(requests['completed'])}")
        """
        response = await self._request(
            "GET",
            f"/api/v1/world-sessions/{session_id}/requests",
            params={"include_completed": str(include_completed).lower()},
        )
        return response

    async def cancel_request(
        self,
        session_id: UUID,
        request_id: UUID,
    ) -> dict[str, str]:
        """
        Cancel a specific AI request in this session.

        Args:
            session_id: Session ID
            request_id: Request ID to cancel

        Returns:
            Success message

        Example:
            >>> result = await client.world_sessions.cancel_request(
            ...     session_id, request_id
            ... )
            >>> print(result["message"])
        """
        response = await self._request(
            "POST",
            f"/api/v1/world-sessions/{session_id}/requests/{request_id}/cancel",
        )
        return response

    async def cancel_all_requests(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Cancel all active requests in this session.

        Args:
            session_id: Session ID

        Returns:
            Dict with cancelled request count

        Example:
            >>> result = await client.world_sessions.cancel_all_requests(session_id)
            >>> print(f"Cancelled {result['cancelled_count']} requests")
        """
        response = await self._request(
            "POST",
            f"/api/v1/world-sessions/{session_id}/requests/cancel-all",
        )
        return response

    async def cancel_session_requests(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Cancel all active requests via session-level cancel endpoint.

        Args:
            session_id: Session ID

        Returns:
            Dict with cancelled request count
        """
        return await self._request(
            "POST",
            f"/api/v1/world-sessions/{session_id}/cancel",
        )
