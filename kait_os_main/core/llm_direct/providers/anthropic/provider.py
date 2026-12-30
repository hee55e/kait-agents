"""
Anthropic Provider
Claude 모델 지원
"""

import logging
from typing import Any

from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from ...base import BaseLLMProvider
from ...utils import APIKeyManager, ClientPool, make_pool_key, shared_verify_context
from .modules import (
    AnthropicProviderConfigToolsMixin,
    AnthropicProviderInteractionMixin,
    AnthropicProviderRequestContractMixin,
)

logger = logging.getLogger(__name__)

# ✅ Client Pool (thread-safe, shared utility)
_client_pool: ClientPool[AsyncAnthropic] = ClientPool("anthropic")


class AnthropicProvider(
    AnthropicProviderRequestContractMixin,
    AnthropicProviderConfigToolsMixin,
    AnthropicProviderInteractionMixin,
    BaseLLMProvider,
):
    """Anthropic Claude Provider"""

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)

        # ✅ API Key Resolution (centralized)
        api_key = APIKeyManager.get_api_key_sync("anthropic", api_key)

        # ✅ Auth Context (Token First, Key Fallback)
        auth_ctx = self.get_auth_context()

        # 토큰도 없고 키도 없으면 에러
        if auth_ctx["type"] == "api_key" and not auth_ctx["value"]:
            raise ValueError("Anthropic API key is required (unless using Bearer Token)")

        # ✅ Config extraction (nested config support)
        base_url = self._extract_base_url()

        # ✅ Message Formatter
        self.formatter = self._init_formatter("anthropic")

        # ✅ Client pooling via shared utility
        # pool_key distinguishing auth mode
        pool_key = make_pool_key(
            auth_ctx["value"] if auth_ctx["type"] == "api_key" else "bearer",
            base_url,
            auth_ctx["value"] if auth_ctx["type"] == "bearer" else None,
        )

        def create_client():
            use_bearer = auth_ctx["type"] == "bearer"
            client_kwargs = {
                "api_key": auth_ctx["value"] if not use_bearer else "NOT_REQUIRED",
                "base_url": base_url,
                # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
                "http_client": DefaultAsyncHttpxClient(verify=shared_verify_context()),
            }

            # Authorization Header injection for Bearer Token
            if use_bearer:
                client_kwargs["default_headers"] = {
                    "Authorization": f"Bearer {auth_ctx['value']}"
                }

            return AsyncAnthropic(**client_kwargs)

        self.client = _client_pool.get_or_create(pool_key, create_client)

        # Tool name mapping for sanitization (original <-> safe)
        self._tool_name_map: dict[str, str] = {}
        self._reverse_tool_name_map: dict[str, str] = {}

        logger.info(f"[Anthropic] Initialized with model {model}")

    # supports_structured_output()는 BaseLLMProvider에서 manifest 기반으로 자동 판단
    # Note: _get_attr_or_item is inherited from BaseLLMProvider
    # supports_vision과 supports_tools는 base 클래스에서 config 기반으로 처리됨
