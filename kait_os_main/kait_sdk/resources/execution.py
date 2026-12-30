"""
Execution Resource

API wrapper for async graph execution.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from pydantic import JsonValue

from kait_os_main.kait_sdk.models import (
    CancelExecutionResponse,
    ExecutionListResponse,
    ExecutionResultResponse,
    ExecutionStartRequest,
    ExecutionStartResponse,
    ExecutionStatusResponse,
    SSEEvent,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ExecutionResource(BaseResource):
    """
    Execution API operations.

    Endpoints:
    - POST /api/execution/execute
    - GET  /api/execution/events/{execution_id} (SSE)
    - GET  /api/execution/status/{execution_id}
    - GET  /api/execution/result/{execution_id}
    - GET  /api/execution/list
    - DELETE /api/execution/cancel/{execution_id}
    """

    async def start(self, request: ExecutionStartRequest) -> ExecutionStartResponse:
        response = await self._request(
            "POST",
            "/api/execution/execute",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return ExecutionStartResponse(**response)

    async def stream_events(self, execution_id: UUID) -> AsyncGenerator[SSEEvent, None]:
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        headers = await self._auth.get_headers()
        async with self._http_client.stream(
            "GET",
            f"{self._base_url}/api/execution/events/{execution_id}",
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                yield event

    async def get_status(self, execution_id: UUID) -> ExecutionStatusResponse:
        response = await self._request("GET", f"/api/execution/status/{execution_id}")
        return ExecutionStatusResponse(**response)

    async def get_reentry_journal_page(
        self,
        execution_id: UUID,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> dict[str, JsonValue]:
        """Read a bounded, seq-ordered durable re-entry journal catch-up page."""
        return await self._request(
            "GET",
            f"/api/execution/reentry/{execution_id}/journal",
            params={"after_seq": after_seq, "limit": limit},
        )

    async def get_result(self, execution_id: UUID) -> ExecutionResultResponse:
        response = await self._request("GET", f"/api/execution/result/{execution_id}")
        return ExecutionResultResponse(**response)

    async def list(self, skip: int = 0, limit: int = 20) -> ExecutionListResponse:
        response = await self._request(
            "GET",
            "/api/execution/list",
            params={"skip": skip, "limit": limit},
        )
        return ExecutionListResponse(**response)

    async def cancel(self, execution_id: UUID) -> CancelExecutionResponse:
        response = await self._request("DELETE", f"/api/execution/cancel/{execution_id}")
        return CancelExecutionResponse(**response)

    async def inject_input(
        self,
        execution_id: UUID,
        user_message: Any,
        attachments: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Inject user input into a running execution.

        Args:
            execution_id: Execution ID
            user_message: Input message payload (text or multimodal)
            attachments: Optional attachment list
            metadata: Optional metadata payload

        Returns:
            Injection request status payload
        """
        payload = {
            "user_message": user_message,
            "attachments": attachments,
            "metadata": metadata,
        }
        return await self._request("POST", f"/api/execution/inject/{execution_id}", json=payload)
