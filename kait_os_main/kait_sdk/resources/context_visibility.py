"""
Context Visibility API Resource

Provides context visibility and token metrics:
- Get AI instance context state
- Get processor token metrics
- Get AI instance token summary
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    ContextStateResponse,
    ContextVisibilityRequest,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ContextVisibilityResource(BaseResource):
    """
    Context Visibility API wrapper for token metrics and context state.
    """

    async def get_context_state(
        self,
        ai_instance_id: UUID,
        session_id: UUID | None = None,
        include_breakdown: bool = True,
    ) -> ContextStateResponse:
        """
        Get AI instance context state with token metrics.

        Args:
            ai_instance_id: AI instance ID
            session_id: Optional session ID for actual message history
            include_breakdown: Include detailed token breakdown

        Returns:
            ContextStateResponse with detailed context state

        Example:
            >>> state = await client.context_visibility.get_context_state(
            ...     ai_instance_id=ai_id,
            ...     session_id=session_id,
            ...     include_breakdown=True
            ... )
            >>> print(f"Total tokens: {state.data['total_tokens_used']}")
        """
        payload = ContextVisibilityRequest(
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            include_breakdown=include_breakdown,
        )

        response = await self._request(
            "POST",
            "/context-visibility/state",
            json=payload.model_dump(mode="json"),
        )
        return ContextStateResponse(**response)

    async def get_processor_metrics(
        self,
        processor_id: UUID,
        session_id: UUID | None = None,
    ) -> dict[str, Any]:
        """
        Get token metrics for specific processor.

        Args:
            processor_id: Processor ID
            session_id: Optional session ID

        Returns:
            Dictionary with token metrics

        Example:
            >>> metrics = await client.context_visibility.get_processor_metrics(
            ...     processor_id=processor_id,
            ...     session_id=session_id
            ... )
            >>> print(f"Used tokens: {metrics['used_tokens']}")
            >>> print(f"Context limit: {metrics['context_limit']}")
        """
        params = {}
        if session_id:
            params["session_id"] = str(session_id)

        response = await self._request(
            "GET",
            f"/context-visibility/processor/{processor_id}/metrics",
            params=params,
        )
        return response

    async def get_ai_instance_summary(
        self,
        ai_instance_id: UUID,
        session_id: UUID | None = None,
    ) -> dict[str, Any]:
        """
        Get AI instance token metrics summary (for UI display).

        Args:
            ai_instance_id: AI instance ID
            session_id: Optional session ID

        Returns:
            Dictionary with summary metrics

        Example:
            >>> summary = await client.context_visibility.get_ai_instance_summary(
            ...     ai_instance_id=ai_id,
            ...     session_id=session_id
            ... )
            >>> print(f"Total processors: {summary['total_processors']}")
            >>> print(f"Total tokens: {summary['total_tokens_used']}")
            >>> print(f"Usage: {summary['usage_percentage']}")
        """
        params = {}
        if session_id:
            params["session_id"] = str(session_id)

        response = await self._request(
            "GET",
            f"/context-visibility/ai-instance/{ai_instance_id}/summary",
            params=params,
        )
        return response
