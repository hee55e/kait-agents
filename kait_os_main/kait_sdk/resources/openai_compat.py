"""
OpenAI Compatibility Resource

API wrapper for OpenAI-compatible endpoints (/v1/*).

Allows using KAIT with OpenAI-compatible clients.
"""

from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.kait_sdk.models.openai_compat import (
    OpenAIChatRequest,
    OpenAIChatResponse,
    OpenAIModelList,
    OpenAIStreamChunk,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class OpenAICompatResource(BaseResource):
    """
    OpenAI Compatibility operations.

    Provides OpenAI-compatible API endpoints:
    - /v1/chat/completions
    - /v1/models

    Use your KAIT AI instances as "models" in OpenAI clients.
    """

    async def chat_completions(
        self,
        request: OpenAIChatRequest,
    ) -> OpenAIChatResponse:
        """
        Create chat completion (non-streaming).

        Args:
            request: OpenAI chat request

        Returns:
            OpenAI chat response

        Example:
            >>> from kait_os_main.kait_sdk.models import OpenAIChatRequest, OpenAIChatMessage
            >>> response = await client.openai_compat.chat_completions(
            ...     OpenAIChatRequest(
            ...         model="my-ai-instance",
            ...         messages=[
            ...             OpenAIChatMessage(role="user", content="Hello!")
            ...         ],
            ...         stream=False
            ...     )
            ... )
            >>> print(response.choices[0].message.content)

        Note:
            Requires API key authentication. Use Bearer token in Authorization header.
        """
        response = await self._request(
            "POST",
            "/v1/chat/completions",
            json=request.model_dump(exclude_none=True),
        )
        return OpenAIChatResponse(**response)

    async def chat_completions_stream(
        self,
        request: OpenAIChatRequest,
    ) -> AsyncGenerator[OpenAIStreamChunk, None]:
        """
        Create chat completion (streaming).

        Args:
            request: OpenAI chat request with stream=True

        Yields:
            OpenAI stream chunks

        Example:
            >>> from kait_os_main.kait_sdk.models import OpenAIChatRequest, OpenAIChatMessage
            >>> request = OpenAIChatRequest(
            ...     model="my-ai-instance",
            ...     messages=[OpenAIChatMessage(role="user", content="Hello!")],
            ...     stream=True
            ... )
            >>> async for chunk in client.openai_compat.chat_completions_stream(request):
            ...     if chunk.choices[0].delta.content:
            ...         print(chunk.choices[0].delta.content, end="")

        Note:
            Returns Server-Sent Events (SSE) stream.
        """
        # Set stream to True
        request.stream = True

        headers = await self._auth.get_headers()

        async with self._http_client.stream(
            "POST",
            f"{self._base_url}/v1/chat/completions",
            json=request.model_dump(exclude_none=True),
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            # Parse SSE stream
            async for line in response.aiter_lines():
                payload = line.strip()
                if not payload:
                    continue
                if payload.startswith("data:"):
                    payload = payload[5:].strip()
                if not payload:
                    continue
                if payload == "[DONE]":
                    break

                import json

                try:
                    chunk_data = json.loads(payload)
                    yield OpenAIStreamChunk(**chunk_data)
                except json.JSONDecodeError:
                    continue

    async def list_models(self) -> OpenAIModelList:
        """
        List available models (AI instances).

        Returns:
            OpenAI model list

        Example:
            >>> models = await client.openai_compat.list_models()
            >>> for model in models.data:
            ...     print(f"Model: {model.id}")

        Note:
            Each AI instance appears as a "model".
            Use the AI instance name as model ID in chat requests.
        """
        response = await self._request("GET", "/v1/models")
        return OpenAIModelList(**response)

    async def list_sessions(
        self,
        *,
        model: str = "default",
        limit: int = 200,
        days_back: int | None = None,
    ) -> dict[str, Any]:
        """OpenAI 토큰 컨텍스트의 세션 목록을 조회한다."""
        params: dict[str, Any] = {"model": model, "limit": limit}
        if days_back is not None:
            params["days_back"] = days_back
        return await self._request("GET", "/v1/sessions", params=params)

    async def get_session_history(self, session_id: str) -> list[dict[str, Any]]:
        """OpenAI 토큰 컨텍스트의 세션 히스토리를 조회한다."""
        payload = await self._request("GET", f"/v1/sessions/{session_id}/history")
        if isinstance(payload, list):
            return [dict(item) for item in payload if isinstance(item, dict)]
        return []
