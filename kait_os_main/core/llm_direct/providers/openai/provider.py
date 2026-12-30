"""
OpenAI Provider
순수 OpenAI API만 지원
"""

import logging
from typing import Any
from urllib.parse import urlparse

from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from ...base import BaseLLMProvider, SemanticStablePrefixHint
from ...utils import APIKeyManager, ClientPool, make_pool_key, shared_verify_context
from .compatibility import OpenAICompatibility
from .modules import (
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    OpenAIProviderInvocationMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
)

logger = logging.getLogger(__name__)

# ✅ Client Pool (thread-safe, shared utility)
_client_pool: ClientPool[AsyncOpenAI] = ClientPool("openai")


class OpenAIProvider(
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
    OpenAIProviderInvocationMixin,
    BaseLLMProvider,
):
    """OpenAI 공식 API Provider"""

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)

        # ✅ API Key Resolution (centralized)
        api_key = self.bearer_token or APIKeyManager.get_api_key_sync("openai", api_key)
        if not api_key:
            raise ValueError("OpenAI API key is required")

        # ✅ Config extraction (nested config support)
        base_url = self._extract_base_url()

        # ✅ Client pooling via shared utility
        pool_key = make_pool_key(api_key, base_url)

        def create_client():
            # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
            http_client = DefaultAsyncHttpxClient(verify=shared_verify_context())
            if base_url:
                logger.info(f"[OpenAI] Using custom endpoint: {base_url}")
                return AsyncOpenAI(api_key=api_key, base_url=base_url, http_client=http_client)
            return AsyncOpenAI(api_key=api_key, http_client=http_client)

        self.client = _client_pool.get_or_create(pool_key, create_client)
        self._resolved_api_key = api_key

        # 이미지 캐시 (중복 저장 방지)
        self._image_cache: dict[str, str] = {}

        # ✅ Message Formatter
        self.formatter = self._init_formatter("openai", provider_config=self.config, base_url=base_url)

        logger.debug(f"OpenAI provider initialized: {model}")

    def _supports_semantic_stable_prefix_hint(self) -> bool:
        if not self.supports_capability("text") or not self._resolved_api_key:
            return False

        config_scope = self.config if isinstance(self.config, dict) else {}
        nested = config_scope.get("config")
        if isinstance(nested, dict):
            config_scope = nested
        auth_mode = str(config_scope.get("auth_mode") or "api_key").strip().lower()
        if auth_mode != "api_key" or self.bearer_token:
            return False

        base_url = self._extract_base_url()
        if not base_url:
            return True
        try:
            return (urlparse(str(base_url)).hostname or "").lower() == "api.openai.com"
        except Exception:
            return False

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        if self._semantic_stable_prefix_cache_opted_out():
            self.config["__semantic_stable_prefix_cache_disabled"] = True
            return

        operator_key = OpenAICompatibility._resolve_prompt_cache_key(self.config)
        generated_key = getattr(self, "_semantic_stable_prefix_generated_key", None)
        if operator_key and operator_key != generated_key:
            return
        if not self._supports_semantic_stable_prefix_hint():
            return

        key = self._derive_semantic_stable_prefix_key("openai", hint)
        if not key:
            return
        self.config["prompt_cache_key"] = key
        self._semantic_stable_prefix_generated_key = key

    # supports_vision과 supports_tools는 base 클래스에서 config 기반으로 처리됨
