"""
KAIT LLM Direct - LangChain 없는 직접 LLM 통합

DSL 준비: ProviderRegistry를 통한 Provider 인스턴스 생성
if-else 체인 제거, manifest 기반 확장 가능한 아키텍처
"""

import logging
from contextlib import aclosing
from typing import Any

from kait_os_main.core.common.enums import SegmentType

from .base import BaseLLMProvider, SemanticStablePrefixHint, stream_lifetime
from .credential_boundary import project_messages_for_provider
from .providers.registry import get_provider_registry

logger = logging.getLogger(__name__)


def _outgoing_messages(messages):
    projected, report = project_messages_for_provider(messages)
    if report.rewritten:
        logger.debug(
            "[DirectLLM] credential projection redacted %s message(s): %s",
            report.rewritten, ",".join(report.patterns),
        )
    return projected


class DirectLLM:
    """통합 LLM 인터페이스"""

    def __init__(self, provider: str, model: str, api_key: str = None, **config):
        """
        DirectLLM 초기화

        Args:
            provider: LLM 제공자 (openai, anthropic, google, custom 등)
            model: 모델 이름
            api_key: API 키
            **config: 추가 설정
        """
        self.provider_name = provider.lower()
        self.model = model
        self.api_key = api_key
        # Not a provider option or a caller-controlled switch, even on a local runner.
        config.pop("credential_projection", None)
        self.config = config

        # 제공자 인스턴스 생성
        self.provider = self._create_provider()

    def _create_provider(self) -> BaseLLMProvider:
        """
        제공자 인스턴스 생성

        DSL 준비: ProviderRegistry를 통한 Pure Dispatcher 패턴
        """
        registry = get_provider_registry()
        return registry.create_provider(
            provider=self.provider_name, model=self.model, api_key=self.api_key, config=self.config
        )

    async def ainvoke(self, messages):
        """비동기 호출"""
        return await self.provider.ainvoke(_outgoing_messages(messages))

    def supports_stream_admission(self, messages):
        from .stream_admission import supports_stream_admission

        return supports_stream_admission(self.provider, messages)

    async def measure_stream_request(self, messages):
        from .stream_admission import measure_stream_request

        return await measure_stream_request(self.provider, _outgoing_messages(messages))

    async def astream(self, messages, *, _admission=None):
        """비동기 스트리밍"""
        projected = _outgoing_messages(messages)
        try:
            options = {} if _admission is None else {"_admission": _admission}
            async with stream_lifetime(aclosing(self.provider.astream(projected, **options))) as _owned_stream:
                async for chunk in _owned_stream:
                    # 디버그: native_tool_result 이벤트 통과 확인
                    if isinstance(chunk, dict) and chunk.get("type") == SegmentType.NATIVE_TOOL_RESULT:
                        logger.info(
                            f"[DirectLLM] 🔄 PASSING THROUGH native_tool_result: tool={chunk.get('tool_name')}, provider={chunk.get('provider')}"
                        )
                    yield chunk
        except StopAsyncIteration:
            # StopAsyncIteration은 정상 종료가 아닌 에러
            logger.error("Provider returned StopAsyncIteration - this should not happen")
            raise RuntimeError("Async generator unexpectedly stopped")
        except RuntimeError as e:
            if "StopAsyncIteration" in str(e) or "empty response" in str(e).lower():
                logger.error(f"Provider error: {e}")
                # Gemini API 문제일 수 있으므로 재시도 또는 다른 처리 필요
                raise
            else:
                raise

    def bind_tools(self, tools):
        """도구 바인딩"""
        self.provider.bind_tools(tools)
        # ProviderRegistry copies config into the provider, so mirror the bound
        # tool list onto the wrapper config to keep both views consistent.
        if isinstance(getattr(self, "config", None), dict):
            provider_config = getattr(self.provider, "config", None)
            bound = (
                provider_config.get("tools")
                if isinstance(provider_config, dict)
                else None
            )
            self.config["tools"] = bound if isinstance(bound, list) else tools
        return self

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        """Forward a provider-neutral stable-prefix advisory to the provider."""
        self.provider.apply_semantic_stable_prefix_hint(hint)

    # 프로바이더 속성
    @property
    def provider(self) -> BaseLLMProvider:
        return self._provider

    @provider.setter
    def provider(self, value: BaseLLMProvider):
        self._provider = value

    def supports_streaming(self) -> bool:
        return self.provider.supports_streaming()

    def requires_streaming(self) -> bool:
        return bool(getattr(self.provider, "requires_streaming", lambda: False)())

    def supports_tools(self) -> bool:
        return self.provider.supports_tools()

    def supports_vision(self) -> bool:
        return self.provider.supports_vision()

    def supports_structured_output(self) -> bool:
        """Structured Output 지원 여부"""
        return self.provider.supports_structured_output()

    def set_response_schema(self, schema: dict[str, Any]) -> "DirectLLM":
        """응답 스키마 설정 (Structured Output 활성화)"""
        self.provider.set_response_schema(schema)
        return self

    @property
    def _model_supports(self) -> list | None:
        """Provider의 모델 지원 정보 (디버깅용)"""
        return getattr(self.provider, "_model_supports", None)


# 편의를 위한 export
from .message import AIMessage, HumanMessage, Message, SystemMessage, ToolMessage


def create_llm_client(provider: str, model: str, api_key: str = None, **config) -> "LLMClient":
    """
    LLM 클라이언트 팩토리 함수

    Args:
        provider: LLM 제공자 (openai, anthropic, google)
        model: 모델 이름
        api_key: API 키
        **config: 추가 설정 (temperature 등)

    Returns:
        LLMClient 인스턴스
    """
    return LLMClient(provider, model, api_key, **config)


class LLMClient:
    """
    간단한 LLM 클라이언트 (동기 스타일 API)

    LLMHandler에서 사용하는 간단한 generate() 메서드 제공
    """

    def __init__(self, provider: str, model: str, api_key: str = None, **config):
        self.direct_llm = DirectLLM(provider, model, api_key, **config)

    async def generate(self, messages: list, max_tokens: int = 1000) -> dict[str, Any]:
        """
        메시지로 텍스트 생성

        Args:
            messages: 메시지 리스트 [{"role": "...", "content": "..."}]
            max_tokens: 최대 토큰

        Returns:
            {"content": "생성된 텍스트"}
        """
        # 메시지 형식 변환
        formatted_messages = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")

            if role == "system":
                formatted_messages.append(SystemMessage(content))
            elif role == "user":
                formatted_messages.append(HumanMessage(content))
            elif role == "assistant":
                formatted_messages.append(AIMessage(content))
            else:
                formatted_messages.append(HumanMessage(content))

        # 비동기 호출
        result = await self.direct_llm.ainvoke(formatted_messages)

        # 결과 추출
        if hasattr(result, "content"):
            return {"content": result.content}
        elif isinstance(result, dict):
            if "content" in result:
                return {"content": result.get("content")}
            return {"content": result}
        else:
            return {"content": result}


__all__ = [
    "DirectLLM",
    "BaseLLMProvider",
    "SemanticStablePrefixHint",
    "Message",
    "SystemMessage",
    "HumanMessage",
    "AIMessage",
    "ToolMessage",
    "create_llm_client",
    "LLMClient",
]
