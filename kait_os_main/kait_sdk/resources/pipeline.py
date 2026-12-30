"""
Pipeline Control Resource

Runtime control API wrapper for pipeline execution control mode.
Covers /api/pipeline/control/* endpoints only.
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.resources.base import BaseResource


class PipelineResource(BaseResource):
    """
    Pipeline runtime control operations.

    Provides manual/auto control over execution checkpoints:
    - Set control mode
    - Send decisions and feedback
    - Query session info
    - Cleanup and pause/resume
    """

    async def set_control_mode(
        self,
        session_id: UUID,
        mode: str,
        control_levels: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        """
        Set pipeline execution control mode.

        Args:
            session_id: Session ID
            mode: "auto" or "manual"
            control_levels: Optional control level config
                {
                    "tool_calls": bool,      # Approve tool calls
                    "iterations": bool,      # Check recursive iterations
                    "processor_boundary": bool  # Check processor boundaries
                }

        Returns:
            {"status": "success", "mode": "...", "control_levels": {...}}
        """
        response = await self._request(
            "POST",
            f"/api/pipeline/control/{session_id}/mode",
            json={
                "mode": mode,
                "control_levels": control_levels,
            },
        )
        return response

    async def send_decision(
        self,
        session_id: UUID,
        action: str,
        new_input: str | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        """
        Send decision at checkpoint (manual mode).

        Args:
            session_id: Session ID
            action: "continue", "modify", "feedback", "skip", "cancel"
            new_input: Modified input (for "modify" action)
            feedback: Feedback message (for "feedback" action)

        Returns:
            {"status": "success", "message": "..."}
        """
        response = await self._request(
            "POST",
            f"/api/pipeline/control/{session_id}/decision",
            json={
                "action": action,
                "new_input": new_input,
                "feedback": feedback,
            },
        )
        return response

    async def send_feedback(
        self,
        session_id: UUID,
        content: str,
    ) -> dict[str, Any]:
        """
        Send feedback during auto execution.

        Args:
            session_id: Session ID
            content: Feedback message

        Returns:
            {"status": "success", "message": "..."}
        """
        response = await self._request(
            "POST",
            f"/api/pipeline/control/{session_id}/feedback",
            json={"content": content},
        )
        return response

    async def get_session_info(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Get pipeline control session info.

        Args:
            session_id: Session ID

        Returns:
            Session info with mode, control levels, queue status
        """
        response = await self._request(
            "GET",
            f"/api/pipeline/control/{session_id}/info",
        )
        return response

    async def get_all_sessions(self) -> list[str]:
        """
        Get all active control sessions.

        Returns:
            List of session IDs
        """
        response = await self._request(
            "GET",
            "/api/pipeline/control/sessions",
        )
        return response

    async def cleanup_session(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Cleanup pipeline control session.

        Args:
            session_id: Session ID to cleanup

        Returns:
            {"status": "success", "message": "..."}
        """
        response = await self._request(
            "DELETE",
            f"/api/pipeline/control/{session_id}/cleanup",
        )
        return response

    async def pause(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Pause pipeline execution.

        Args:
            session_id: Session ID

        Returns:
            {"status": "success", "message": "..."}
        """
        response = await self._request(
            "POST",
            f"/api/pipeline/control/{session_id}/pause",
        )
        return response

    async def resume(
        self,
        session_id: UUID,
    ) -> dict[str, Any]:
        """
        Resume paused pipeline execution.

        Args:
            session_id: Session ID

        Returns:
            {"status": "success", "message": "..."}
        """
        response = await self._request(
            "POST",
            f"/api/pipeline/control/{session_id}/resume",
        )
        return response
