"""
Mock LLM Provider for Testing
API 호출 없이 더미 응답을 반환하는 테스트용 Provider
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any

from ...base import BaseLLMProvider

logger = logging.getLogger(__name__)


class MockProvider(BaseLLMProvider):
    """테스트용 Mock LLM Provider"""

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)
        self.call_count = 0
        self.last_messages = None

    def _resolve_mock_response(self) -> str:
        """Resolve configured mock response from direct or nested ProcessorUnit config."""
        cfg = self.config if isinstance(self.config, dict) else {}
        direct_response = cfg.get("mock_response")
        if direct_response is not None:
            return str(direct_response)

        nested_cfg = cfg.get("config")
        if isinstance(nested_cfg, dict):
            nested_response = nested_cfg.get("mock_response")
            if nested_response is not None:
                return str(nested_response)

        return f"Mock response from {self.model}"

    async def ainvoke(self, messages: list[Any]) -> Any:
        """비동기 호출 - 더미 응답 반환"""
        self.call_count += 1
        self.last_messages = messages

        mock_response = self._resolve_mock_response()

        return MockResponse(content=mock_response)

    async def astream(self, messages: list[Any]) -> AsyncGenerator:
        """비동기 스트리밍 - 청크 단위로 더미 응답 반환"""
        self.call_count += 1
        self.last_messages = messages

        mock_response = self._resolve_mock_response()

        # 스트리밍 청크로 분할. StreamingHandler의 canonical chunk type은
        # ChunkType.CONTENT.value == "content"다. 과거 "content_chunk"/"final"
        # 값은 라우터에서 소비되지 않아 live text/final response가 비어지는
        # 테스트-provider 전용 단절을 만들었다.
        chunks = mock_response.split()
        for i, chunk in enumerate(chunks):
            yield {
                "type": "content",
                "content": chunk + (" " if i < len(chunks) - 1 else ""),
            }

    def bind_tools(self, tools: list[dict[str, Any]]):
        """도구 바인딩 - Mock은 도구를 저장만 함"""
        self.tools = tools
        logger.debug(f"[MockProvider] Bound {len(tools)} tools")

    def _convert_utcp_to_native(self, tool: dict[str, Any]) -> Any:
        """UTCP 도구를 그대로 반환 (변환 불필요)"""
        return tool

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        """Mock은 도구 호출을 하지 않음"""
        return None

    def _convert_messages_for_api(self, messages: list[Any]) -> Any:
        """메시지를 그대로 반환 (변환 불필요)"""
        return messages

    def supports_streaming(self) -> bool:
        return True

    def supports_tools(self) -> bool:
        return True

    def supports_vision(self) -> bool:
        return False


class MockResponse:
    """Mock LLM 응답 객체"""

    def __init__(self, content: str, tool_calls: list[dict] = None):
        self.content = content
        self.tool_calls = tool_calls or []

    def __str__(self):
        return self.content
