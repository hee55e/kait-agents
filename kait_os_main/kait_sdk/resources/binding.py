"""
Binding Resource

API wrapper for Binding AI fill endpoints.
"""

from collections.abc import AsyncGenerator

from kait_os_main.kait_sdk.models import BindingFillRequest, BindingFillResponse, SSEEvent
from kait_os_main.kait_sdk.resources.base import BaseResource


class BindingResource(BaseResource):
    """Binding API operations."""

    async def fill(self, request: BindingFillRequest) -> BindingFillResponse:
        response = await self._request(
            "POST",
            "/api/v1/binding/fill",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return BindingFillResponse(**response)

    async def fill_stream(self, request: BindingFillRequest) -> AsyncGenerator[SSEEvent, None]:
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        headers = await self._auth.get_headers()
        async with self._http_client.stream(
            "POST",
            f"{self._base_url}/api/v1/binding/fill/stream",
            json=request.model_dump(mode="json", exclude_none=True),
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                yield event

    async def health(self) -> dict:
        return await self._request("GET", "/api/v1/binding/health", auth_required=False)
