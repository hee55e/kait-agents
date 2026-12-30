"""
Custom Provider
사용자 정의 OpenAI 호환 API 지원

2025 Best Practices:
- Timeout 설정: connect=5s, read=30s, write=5s
- Exponential backoff retry (최대 3회)
- Rate limit (429) 및 5xx 에러 자동 재시도
- Idempotency key 지원 (중복 요청 방지)
"""

import asyncio
import copy
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from openai import APIConnectionError, APIError, APITimeoutError, AsyncOpenAI, DefaultAsyncHttpxClient, RateLimitError
from kait_os_main.core.common.backoff import compute_backoff_delay
from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.token_usage import build_provider_tool_context_trace_from_request
from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload
from kait_os_main.core.common.provider_special_tokens import sanitize_wire_messages
from kait_os_main.core.common.tool_result_normalizer import tool_result_content_has_media_part
from kait_os_main.core.common.tool_result_summary import summarize_tool_result

from ...base import BaseLLMProvider
from ...message import Message
from ..common import build_finish_reason_event, build_openai_compat_assistant_content
from ...utils import APIKeyManager, ClientPool, ToolCallAccumulator, make_pool_key, ReasoningMapper, resolve_streaming_tool_names, shared_verify_context
from kait_os_main.utils.logger import fingerprint_secret

logger = logging.getLogger(__name__)

# ✅ Client Pool (thread-safe, shared utility)
_client_pool: ClientPool[AsyncOpenAI] = ClientPool("custom")


class CustomProviderResponseShapeError(RuntimeError):
    """The endpoint answered HTTP 200 with a document that is not a chat completion.

    A wrong ``base_url`` path commonly returns a health/status JSON document with
    a success status code.  Returning an empty assistant message there hides the
    real cause behind a downstream "no final response token" failure, so this
    error carries the observed payload identity instead.
    """

    def __init__(self, *, base_url: str | None, model: str | None, observed: dict[str, Any]) -> None:
        self.base_url = base_url
        self.model = model
        self.observed = dict(observed or {})
        super().__init__(self._build_message())

    def _build_message(self) -> str:
        observed_keys = ", ".join(sorted(self.observed)) or "none"
        return (
            "The custom endpoint returned a successful HTTP response that is not a chat completion, "
            f"so there is no assistant message to read. model={self.model}, base_url={self.base_url}, "
            f"observed_payload_fields=[{observed_keys}]. "
            "Check that the endpoint path points at the chat-completions route "
            "(usually ending in /chat/completions) rather than a health, status, or docs page."
        )



class CustomProvider(BaseLLMProvider):
    """사용자 정의 OpenAI 호환 API Provider"""

    _REASONING_FIELDS = (
        "reasoning_content",
        "reasoning",
        "thinking",
        "thinking_content",
        "reasoningContent",
        "thinkingContent",
        "thought",
        "thought_summary",
    )
    _REASONING_PART_TYPES = {
        "reasoning",
        "reasoning_content",
        "thinking",
        "thinking_content",
        "thought",
        "analysis",
    }

    @staticmethod
    def _normalize_openai_base_url(base_url: str) -> str:
        """Normalize OpenAI-compatible endpoint URL to SDK base_url form."""
        normalized = str(base_url or "").strip()
        if not normalized:
            return normalized

        normalized = normalized.rstrip("/")
        endpoint_suffixes = (
            "/chat/completions",
            "/responses",
            "/completions",
            "/v1/chat/completions",
            "/v1/responses",
            "/v1/completions",
        )
        for suffix in endpoint_suffixes:
            if normalized.lower().endswith(suffix):
                normalized = normalized[: -len(suffix)].rstrip("/")
                # /chat/completions 제거 후 루트만 남으면 OpenAI SDK 호환을 위해 /v1 보정
                if suffix.startswith("/v1/") and not normalized.lower().endswith("/v1"):
                    normalized = f"{normalized}/v1"
                break
        return normalized

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        # ✅ Strip 'custom/' prefix if present (Fix for DashScope 401 on "custom/glm-4.7")
        if model.lower().startswith("custom/"):
            model = model[7:]
            logger.info(f"[Custom] Stripped prefix: model normalized to '{model}'")
            
        super().__init__(model, api_key, config)

        # ✅ Base URL (required for custom provider)
        base_url = APIKeyManager.get_base_url("custom", (config.get("base_url") or config.get("api_base")) if config else None)
        if not base_url:
            raise ValueError("Custom provider requires base_url in config or CUSTOM_BASE_URL environment variable")
        normalized_base_url = self._normalize_openai_base_url(base_url)
        if normalized_base_url != base_url:
            logger.info("[Custom] Normalized base_url: %s -> %s", base_url, normalized_base_url)
        base_url = normalized_base_url

        # ✅ API Key Resolution (centralized, optional for custom)
        api_key = self.bearer_token or APIKeyManager.get_api_key_sync("custom", api_key)
        
        # Strip whitespace (crucial for keys from env/files)
        if api_key:
            api_key = api_key.strip()
            logger.debug(
                "[Custom] Initialized with API key id: %s",
                fingerprint_secret(api_key, namespace="provider_api_key"),
            )

        # 사용자 정의 헤더 (선택적)
        headers = (config or {}).get("headers") or {}

        # ✅ 2025 Best Practice: Timeout 설정
        timeout_config = config.get("timeout", {}) if config else {}
        timeout = httpx.Timeout(
            timeout=timeout_config.get("total", 600.0),
            connect=timeout_config.get("connect", 5.0),
            read=timeout_config.get("read", 300.0),
            write=timeout_config.get("write", 5.0),
        )

        # ✅ Retry 설정
        self.max_retries = config.get("max_retries", 3) if config else 3
        self.retry_delay_base = 1.0

        # ✅ Message Formatter
        self.formatter = self._init_formatter("openai", provider_config=self.config, base_url=base_url)

        # ✅ Client pooling via shared utility
        # Do not inherit another caller's default headers on a shared endpoint/key.
        header_scope = fingerprint_secret(json.dumps(headers, sort_keys=True), namespace="provider_headers", digest_chars=64)
        pool_key = make_pool_key(base_url, api_key, header_scope)

        def create_client():
            return AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                default_headers=headers,
                timeout=timeout,
                max_retries=0,  # SDK 자동 재시도 비활성화 (우리가 직접 제어)
                # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
                http_client=DefaultAsyncHttpxClient(verify=shared_verify_context()),
            )

        self.client = _client_pool.get_or_create(pool_key, create_client)
        
        # ✅ Client Pool Re-enabled (2026-01-26)
        # Auth issues (401/404) were resolved by fixing LLMFactory config coupling.
        # It is now safe to reuse clients.
        self.base_url = base_url
        logger.debug(
            "[Custom] Initialized with model %s at %s (API key id: %s)",
            model,
            base_url,
            fingerprint_secret(api_key, namespace="provider_api_key"),
        )

    def _is_retryable_error(self, error: Exception) -> bool:
        """에러가 재시도 가능한지 판단"""
        # ✅ 2025 Best Practice: 재시도 가능한 에러만 재시도
        if isinstance(error, (APITimeoutError, APIConnectionError)):
            return True  # 네트워크 오류는 재시도

        if isinstance(error, RateLimitError):
            return True  # Rate limit은 재시도

        if isinstance(error, APIError):
            # 5xx 서버 에러는 재시도, 4xx 클라이언트 에러는 재시도 안함
            status_code = getattr(error, "status_code", None)
            if status_code and 500 <= status_code < 600:
                return True

        return False

    def _get_retry_delay(self, attempt: int, error: Exception) -> float:
        """재시도 대기 시간 계산 (Exponential backoff with jitter)"""
        # ✅ 2025 Best Practice: Retry-After 헤더 확인
        if isinstance(error, (RateLimitError, APIError)):
            retry_after = getattr(error, "retry_after", None)
            if retry_after:
                logger.info(f"[Custom] Retry-After header: {retry_after}s")
                return float(retry_after)

        # Exponential backoff with ±25% jitter (shared delay math).
        return compute_backoff_delay(
            attempt, base_delay=self.retry_delay_base, factor=2.0, jitter=0.25
        )

    async def _call_with_retry(self, api_call, operation_name: str):
        """API 호출 + 자동 재시도 로직"""
        last_error = None

        for attempt in range(self.max_retries + 1):
            try:
                return await api_call()

            except Exception as e:
                last_error = e

                if not self._is_retryable_error(e):
                    logger.error(f"[Custom {operation_name}] Non-retryable error: {e}")
                    raise

                if attempt < self.max_retries:
                    delay = self._get_retry_delay(attempt, e)
                    logger.warning(
                        f"[Custom {operation_name}] Attempt {attempt + 1}/{self.max_retries + 1} failed: {e}. "
                        f"Retrying in {delay:.2f}s..."
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(f"[Custom {operation_name}] All {self.max_retries + 1} attempts failed")
                    raise

        # 이 줄에 도달하면 모든 재시도 실패
        raise last_error

    def _get_extra_config(self, key: str) -> dict[str, Any]:
        """Safe extraction of extra JSON config dicts from the manifest-linked config.

        A profile can declare ``extra_body_defaults`` in its manifest so that a
        routing policy (for example a free-only fallback chain) applies without
        every caller having to repeat it. Explicit user config always wins
        outright: a non-empty value here is used as-is and no default is merged
        into it, so an operator who sets one routing key does not silently
        inherit the rest.
        """
        val = (self.config or {}).get(key, {})
        if isinstance(val, str) and val.strip():
            try:
                import json
                return json.loads(val)
            except Exception as e:
                logger.warning(f"[Custom] Failed to parse {key} as JSON: {e}")
                return {}
        if isinstance(val, dict) and val:
            return val
        return self._get_manifest_extra_default(key)

    def _get_manifest_extra_default(self, key: str) -> dict[str, Any]:
        """Manifest-declared default for an extra config dict (``extra_body``)."""
        try:
            manifest = self.manifest
        except Exception:
            return {}
        if not isinstance(manifest, dict):
            return {}
        defaults = manifest.get("extra_body_defaults")
        if not isinstance(defaults, dict):
            return {}
        value = defaults.get(key)
        return dict(value) if isinstance(value, dict) else {}

    @staticmethod
    def _observed_payload_fields(response: Any) -> dict[str, Any]:
        """Collect the top-level fields actually present on a provider payload.

        The set of fields is provider-specific, so this reads whatever the payload
        exposes rather than assuming an OpenAI completion shape. Values are
        summarized to short scalars; the goal is to identify the document, not to
        log its body.
        """
        candidates: dict[str, Any] = {}
        try:
            raw = vars(response)
        except TypeError:
            raw = {}
        if isinstance(raw, dict) and raw:
            candidates.update(raw)
        else:
            for key in ("id", "object", "model", "created", "status", "choices"):
                value = getattr(response, key, None)
                if value is not None:
                    candidates[key] = value

        observed: dict[str, Any] = {}
        for key in sorted(candidates):
            if key.startswith("_"):
                continue
            value = candidates[key]
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, (str, int, float)):
                observed[key] = value if not isinstance(value, str) else value[:120]
            elif isinstance(value, (list, tuple)):
                observed[key] = f"list[{len(value)}]"
            elif isinstance(value, dict):
                observed[key] = f"dict[{len(value)}]"
            if len(observed) >= 8:
                break
        return observed

    @classmethod
    def _exposes_choices_field(cls, response: Any) -> bool:
        """True when the payload is structurally a completion, even with no choices.

        Only the complete absence of a ``choices`` field identifies a wrong endpoint.
        A genuine completion with an empty choice list keeps its existing no-op
        behaviour, so this check never reinterprets a working provider response.
        """
        return hasattr(response, "choices")

    @staticmethod
    def _extract_usage_dict(usage: Any) -> dict[str, int]:
        """Normalize an OpenAI-compatible ``usage`` object into the ledger vocabulary.

        The custom transport previously dropped ``response.usage`` entirely, so a
        non-streaming custom call produced no observed input/output counts and the
        token grid had nothing to report. Keep the raw OpenAI-compatible key names;
        ``normalize_usage_payload`` maps them to the canonical buckets.
        """
        if usage is None:
            return {}
        if hasattr(usage, "model_dump"):
            raw = usage.model_dump()
        elif isinstance(usage, dict):
            raw = usage
        else:
            # Attribute-only usage objects from third-party OpenAI-compatible
            # endpoints must not silently drop accounting.
            raw = {
                key: getattr(usage, key)
                for key in (
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "input_tokens",
                    "output_tokens",
                    "prompt_tokens_details",
                )
                if getattr(usage, key, None) is not None
            }
        if not isinstance(raw, dict):
            return {}

        def _int(*keys: str) -> int:
            for key in keys:
                value = raw.get(key)
                if value is None or isinstance(value, bool):
                    continue
                try:
                    return max(0, int(value))
                except (TypeError, ValueError):
                    continue
            return 0

        def _int_from_mapping(mapping: dict[str, Any], *keys: str) -> int:
            for key in keys:
                value = mapping.get(key)
                if value is None or isinstance(value, bool):
                    continue
                try:
                    return max(0, int(value))
                except (TypeError, ValueError):
                    continue
            return 0

        prompt_tokens = _int("prompt_tokens", "input_tokens")
        completion_tokens = _int("completion_tokens", "output_tokens")
        total_tokens = _int("total_tokens")
        if total_tokens <= 0:
            total_tokens = prompt_tokens + completion_tokens

        details = raw.get("prompt_tokens_details")
        if not isinstance(details, dict):
            if hasattr(details, "model_dump"):
                details = details.model_dump()
            elif details is not None:
                details = {
                    key: getattr(details, key)
                    for key in ("cached_tokens", "cache_read_input_tokens", "cache_write_tokens", "cache_creation_input_tokens")
                    if getattr(details, key, None) is not None
                }
        details = details if isinstance(details, dict) else {}
        cached_tokens = _int_from_mapping(details, "cached_tokens", "cache_read_input_tokens")
        cache_write_tokens = _int_from_mapping(details, "cache_write_tokens", "cache_creation_input_tokens")

        usage_dict: dict[str, int] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
        }
        if cache_write_tokens:
            usage_dict["cache_write_tokens"] = cache_write_tokens
        return usage_dict

    async def ainvoke(self, messages: list[Message]) -> Message:
        """비동기 호출 (비스트리밍) with retry"""
        # UTCP 도구를 OpenAI 형식으로 변환
        tools = None
        cfg = self.config or {}
        if self.supports_tools() and cfg.get("tools"):
            tools = [self._convert_utcp_to_native(t) for t in cfg["tools"]]

        # API 호출 파라미터
        start_messages = self._convert_messages_for_api(messages)
        
        # ⚡ Explicit Caching (Qwen/DashScope)
        if cfg.get("use_explicit_caching"):
            # 시스템 메시지에 cache_control 마커 주입
            # (마지막 시스템 메시지의 마지막 컨텐츠 블록에 주입)
            for msg in reversed(start_messages):
                if msg.get("role") == "system":
                    content = msg.get("content")
                    if isinstance(content, str):
                        # 문자열이면 구조화된 컨텐츠로 변환
                        msg["content"] = [
                            {
                                "type": "text", 
                                "text": content,
                                "cache_control": {"type": "ephemeral"}
                            }
                        ]
                    elif isinstance(content, list) and content:
                        # 리스트면 마지막 요소에 마커 추가
                        last_block = content[-1]
                        if isinstance(last_block, dict):
                            last_block["cache_control"] = {"type": "ephemeral"}
                    
                    logger.info(f"[Custom] ⚡ Injected explicit cache marker into system prompt")
                    break # 하나만 주입 (보통 시스템 프롬프트 전체 캐싱)

        kwargs = {
            "model": self.model,
            "messages": start_messages,
            "temperature": cfg.get("temperature", 0.7),
            "stream": False,
        }

        # max_tokens 추가
        max_tokens = cfg.get("max_tokens") or cfg.get("max_output_tokens")
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        if tools:
            kwargs["tools"] = tools
        # Wire-level tool selection. Keeping the tool definitions while blocking
        # calls preserves the provider's cached prefix (removing tools breaks it).
        tool_choice = cfg.get("tool_choice")
        if tool_choice and tools:
            kwargs["tool_choice"] = tool_choice

        # ✅ Structured Output 적용
        if self.response_schema and self.supports_structured_output():
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "kait_response", "strict": False, "schema": self.response_schema},
            }

        # ✅ Reasoning 지원 (Qwen, DeepSeek R1, o1 등)
        if "extra_body" not in kwargs:
            kwargs["extra_body"] = {}
            
        # 1. ReasoningMapper에서 모델별 특화 파라미터 가져오기
        #    OFF도 파라미터가 될 수 있다(deepseek는 reasoning_effort="none"을 보내야
        #    서버 기본 thinking ON을 이긴다). 토글 게이트를 여기서 끊지 않는다.
        mapper_params = ReasoningMapper.get_extra_params(self.model, cfg)
        if mapper_params:
            kwargs["extra_body"].update(mapper_params)
            logger.info(f"[Custom] 🧠 Reasoning (Thinking) params: {mapper_params}")
        elif ReasoningMapper.is_reasoning_enabled(self.model, cfg):
            logger.info("[Custom] 🧠 Reasoning toggle is ON, no model-specific extra params inferred")

        # 2. 사용자 정의 extra_body 병합 (우선순위 높음)
        user_extra_body = self._get_extra_config("extra_body")
        if user_extra_body:
            kwargs["extra_body"].update(user_extra_body)
            logger.info(f"[Custom] 🔌 Injected user extra_body: {list(user_extra_body.keys())}")

        # ✅ Idempotency key 추가
        kwargs["extra_headers"] = {"Idempotency-Key": str(uuid.uuid4())}
        
        # ✅ 추가 쿼리 파라미터
        user_extra_query = self._get_extra_config("extra_query")
        if user_extra_query:
            kwargs["extra_query"] = user_extra_query

        # ✅ 실제 전송 payload 기준 도구 컨텍스트 원장 (다른 프로바이더와 동일 계약)
        tool_context_trace = self._build_tool_context_trace(
            kwargs,
            conversion_path="custom.chat.completions.create.kwargs",
        )

        # ✅ Retry 로직 적용
        async def api_call():
            return await self.client.chat.completions.create(**kwargs)

        try:
            response = await self._call_with_retry(api_call, "ainvoke")
            choices = getattr(response, "choices", None)
            if not isinstance(choices, list) or not choices:
                if not self._exposes_choices_field(response):
                    observed = self._observed_payload_fields(response)
                    logger.error(
                        "[Custom] Endpoint returned a non-chat-completion payload with a success status. "
                        "model=%s, base_url=%s, observed=%s",
                        self.model,
                        self.base_url,
                        observed,
                    )
                    raise CustomProviderResponseShapeError(
                        base_url=self.base_url,
                        model=self.model,
                        observed=observed,
                    )
                logger.info("[Custom] Non-stream response returned empty choices; treating as normal no-op.")
                return Message.assistant("", metadata=self._build_response_metadata(
                    response=response,
                    finish_reason=None,
                    tool_context_trace=tool_context_trace,
                ))

            msg = getattr(choices[0], "message", None)
            if msg is None:
                logger.info("[Custom] Non-stream response missing first choice message; treating as normal no-op.")
                return Message.assistant("", metadata=self._build_response_metadata(
                    response=response,
                    finish_reason=None,
                    tool_context_trace=tool_context_trace,
                ))

            tool_calls = None

            if hasattr(msg, "tool_calls") and msg.tool_calls:
                tool_calls = [
                    {"id": tc.id, "name": tc.function.name, "args": json.loads(tc.function.arguments)}
                    for tc in msg.tool_calls
                ]

            response_metadata = self._build_response_metadata(
                response=response,
                finish_reason=(
                    "refusal" if getattr(msg, "refusal", None)
                    else getattr(choices[0], "finish_reason", None)
                ),
                tool_context_trace=tool_context_trace,
            )

            return Message.assistant(
                build_openai_compat_assistant_content(msg.content, tool_calls),
                tool_calls=tool_calls,
                metadata=response_metadata,
            )

        except Exception as e:
            logger.error(f"[Custom] API call failed after retries: {e}")
            raise

    @staticmethod
    def _normalize_text_piece(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, bytes):
            return value.decode("utf-8")
        if isinstance(value, (int, float, bool)):
            return str(value)
        return ""

    @classmethod
    def _extract_text_from_content_payload(cls, payload: Any) -> str:
        """Extract visible text from provider payload while excluding reasoning blocks."""
        chunks: list[str] = []

        def walk(node: Any, *, reasoning_context: bool) -> None:
            scalar_text = cls._normalize_text_piece(node)
            if scalar_text:
                if not reasoning_context:
                    chunks.append(scalar_text)
                return

            if isinstance(node, list):
                for item in node:
                    walk(item, reasoning_context=reasoning_context)
                return

            if not isinstance(node, dict):
                return

            node_type = str(node.get("type") or "").strip().lower()
            node_reasoning = reasoning_context or node_type in cls._REASONING_PART_TYPES

            for key in cls._REASONING_FIELDS:
                if key in node:
                    walk(node.get(key), reasoning_context=True)

            for key in ("text", "output_text", "value"):
                if key in node:
                    walk(node.get(key), reasoning_context=node_reasoning)

            for key in ("content", "message"):
                if key in node:
                    walk(node.get(key), reasoning_context=node_reasoning)

        walk(payload, reasoning_context=False)
        return "".join(chunks).strip()

    @classmethod
    def _extract_reasoning_from_content_payload(cls, payload: Any) -> str:
        """Extract reasoning text from provider payload (delta.content list/object 포함)."""
        chunks: list[str] = []

        def walk(node: Any, *, reasoning_context: bool) -> None:
            scalar_text = cls._normalize_text_piece(node)
            if scalar_text:
                if reasoning_context:
                    chunks.append(scalar_text)
                return

            if isinstance(node, list):
                for item in node:
                    walk(item, reasoning_context=reasoning_context)
                return

            if not isinstance(node, dict):
                return

            node_type = str(node.get("type") or "").strip().lower()
            node_reasoning = reasoning_context or node_type in cls._REASONING_PART_TYPES

            for key in cls._REASONING_FIELDS:
                if key in node:
                    walk(node.get(key), reasoning_context=True)

            for key in ("text", "output_text", "value"):
                if key in node:
                    walk(node.get(key), reasoning_context=node_reasoning)

            for key in ("content", "message"):
                if key in node:
                    walk(node.get(key), reasoning_context=node_reasoning)

        walk(payload, reasoning_context=False)
        return "".join(chunks)

    @classmethod
    def _merge_reasoning_chunks(cls, *values: Any) -> str:
        merged: list[str] = []
        for raw in values:
            normalized = cls._normalize_text_piece(raw) if isinstance(raw, (str, bytes, int, float, bool)) else ""
            if not normalized and raw is not None and not isinstance(raw, (str, bytes, int, float, bool)):
                normalized = extract_text(raw)
            if not normalized:
                continue
            if normalized in merged:
                continue
            merged.append(normalized)
        return "".join(merged)

    @classmethod
    def _extract_stream_text(cls, content: Any) -> str:
        """Normalize provider-specific streaming content payload to visible text."""
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        text = cls._extract_text_from_content_payload(content)
        if text:
            return text
        return extract_text(content)

    @classmethod
    def _summarize_stream_chunk(cls, chunk: Any) -> dict[str, Any]:
        """Small chunk summary for protocol diagnostics."""
        try:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                return {"choices": 0, "has_usage": bool(getattr(chunk, "usage", None))}

            first = choices[0]
            delta = getattr(first, "delta", None)
            content = getattr(delta, "content", None) if delta is not None else None
            tool_calls = getattr(delta, "tool_calls", None) if delta is not None else None
            reasoning = ""
            if delta is not None:
                reasoning = cls._merge_reasoning_chunks(
                    cls._extract_reasoning_from_content_payload(content),
                    ReasoningMapper.extract_reasoning(delta),
                )
            return {
                "choices": len(choices),
                "delta_type": type(delta).__name__ if delta is not None else None,
                "content_type": type(content).__name__ if content is not None else None,
                "has_content": bool(cls._extract_stream_text(content)),
                "has_reasoning": bool(reasoning),
                "has_tool_calls": bool(tool_calls),
                "has_usage": bool(getattr(chunk, "usage", None)),
            }
        except Exception:
            return {"choices": "unknown"}

    @staticmethod
    def _safe_parse_tool_arguments(raw_arguments: Any) -> dict[str, Any]:
        if raw_arguments is None:
            return {}
        if isinstance(raw_arguments, dict):
            return raw_arguments
        if isinstance(raw_arguments, str):
            text = raw_arguments.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _should_emit_reasoning_stream(cfg: dict[str, Any]) -> bool:
        """UI thinking stream emission policy: explicit opt-in only."""
        if not isinstance(cfg, dict):
            return False

        reasoning_cfg = cfg.get("reasoning")
        if isinstance(reasoning_cfg, dict):
            if isinstance(reasoning_cfg.get("show_reasoning"), bool):
                return reasoning_cfg["show_reasoning"]
            if isinstance(reasoning_cfg.get("enabled"), bool):
                return reasoning_cfg["enabled"]

        if isinstance(cfg.get("show_reasoning"), bool):
            return cfg["show_reasoning"]
        return False

    async def astream(self, messages: list[Message]) -> AsyncGenerator:
        """비동기 스트리밍 with DashScope/Qwen 추론 지원"""
        cfg = self.config or {}
        emit_reasoning_stream = self._should_emit_reasoning_stream(cfg)
        
        if not self.supports_streaming():
            # 스트리밍 미지원시 일반 호출 후 반환 (폴백 로직 복구)
            response = await self.ainvoke(messages)
            yield {"type": "content", "content": extract_text(getattr(response, "content", ""))}
            if response.tool_calls:
                for tc in response.tool_calls:
                    yield {"type": "tool_call", **tc}
            return

        # UTCP 도구 변환
        tools = None
        if self.supports_tools() and cfg.get("tools"):
            tools = [self._convert_utcp_to_native(t) for t in cfg["tools"]]

        start_messages = self._convert_messages_for_api(messages)

        # ⚡ Explicit Caching (Qwen/DashScope)
        if cfg.get("use_explicit_caching"):
            for msg in reversed(start_messages):
                if msg.get("role") == "system":
                    content = msg.get("content")
                    if isinstance(content, str):
                        msg["content"] = [
                            {
                                "type": "text", 
                                "text": content,
                                "cache_control": {"type": "ephemeral"}
                            }
                        ]
                    elif isinstance(content, list) and content:
                        last_block = content[-1]
                        if isinstance(last_block, dict):
                            last_block["cache_control"] = {"type": "ephemeral"}
                    
                    logger.info(f"[Custom Stream] ⚡ Injected explicit cache marker into system prompt")
                    break

        kwargs = {
            "model": self.model,
            "messages": start_messages,
            "temperature": cfg.get("temperature", 0.7),
            "stream": True,
        }

        # max_tokens
        max_tokens = cfg.get("max_tokens") or cfg.get("max_output_tokens")
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        if tools:
            kwargs["tools"] = tools
        # Wire-level tool selection. Keeping the tool definitions while blocking
        # calls preserves the provider's cached prefix (removing tools breaks it).
        tool_choice = cfg.get("tool_choice")
        if tool_choice and tools:
            kwargs["tool_choice"] = tool_choice

        # ✅ Reasoning 지원
        if "extra_body" not in kwargs:
            kwargs["extra_body"] = {}

        is_reasoning = ReasoningMapper.is_reasoning_enabled(self.model, cfg)
        # OFF도 파라미터가 될 수 있다(deepseek의 reasoning_effort="none").
        mapper_params = ReasoningMapper.get_extra_params(self.model, cfg)
        if mapper_params:
            kwargs["extra_body"].update(mapper_params)
            logger.info(f"[Custom Stream] 🧠 Reasoning (Thinking) params: {mapper_params}")
        elif is_reasoning:
            logger.info("[Custom Stream] 🧠 Reasoning toggle is ON, no model-specific extra params inferred")

        # Usage is the accounting source for the token ledger, not a reasoning-only
        # side effect. Request it on every stream so input/output/cache counts are
        # observed even when the reasoning toggle is off.
        stream_options = kwargs.get("stream_options")
        if not isinstance(stream_options, dict):
            stream_options = {}
        stream_options.setdefault("include_usage", True)
        kwargs["stream_options"] = stream_options

        # 2. 사용자 정의 extra_body 병합
        user_extra_body = self._get_extra_config("extra_body")
        if user_extra_body:
            kwargs["extra_body"].update(user_extra_body)
            logger.info(f"[Custom Stream] 🔌 Injected user extra_body: {list(user_extra_body.keys())}")

        # ✅ 추가 쿼리 파라미터
        user_extra_query = self._get_extra_config("extra_query")
        if user_extra_query:
            kwargs["extra_query"] = user_extra_query

        # ✅ 실제 전송 payload 기준 도구 컨텍스트 원장 (다른 프로바이더와 동일 계약)
        tool_context_trace = self._build_tool_context_trace(
            kwargs,
            conversion_path="custom.chat.completions.create.kwargs.stream",
        )

        # ✅ Retry 로직 적용
        async def api_call():
            return await self.client.chat.completions.create(**kwargs)

        try:
            stream = await self._call_with_retry(api_call, "astream")
            if self._tool_context_trace_has_applied_payload(tool_context_trace):
                yield {"type": "response_metadata", "tool_context_trace": tool_context_trace}
            tool_accumulator = ToolCallAccumulator(
                "Custom",
                streaming_tools=resolve_streaming_tool_names(tools),
            )
            
            first_chunk_received = False
            start_time = time.time()
            first_token_timeout = 6.0
            total_chunk_count = 0
            emitted_semantic_events = 0
            observed_semantic_events = 0
            chunk_observations: list[dict[str, Any]] = []

            async for chunk in stream:
                total_chunk_count += 1
                if len(chunk_observations) < 3:
                    chunk_observations.append(self._summarize_stream_chunk(chunk))
                # 1. Usage 정보 먼저 확인 (매 마지막 chunk에 choices 없이 포함될 수 있음)
                usage = getattr(chunk, "usage", None)
                if usage:
                    usage_dict = usage.model_dump() if hasattr(usage, "model_dump") else dict(usage)
                    
                    # ⚡ AliCloud/Qwen Cache Stats Extraction
                    # prompt_tokens_details.cached_tokens (OpenAI Compatible)
                    details = usage_dict.get("prompt_tokens_details") or {}
                    cached = details.get("cached_tokens") or 0
                    created = details.get("cache_creation_input_tokens") or 0
                    
                    # Ensure top-level visibility for UI
                    usage_dict["cached_tokens"] = cached
                    usage_dict["cache_creation_tokens"] = created
                    
                    if cached > 0:
                        logger.info(f"[Custom Stream] 💰 Cache Hit: {cached} tokens (Qwen/DashScope)")
                    if created > 0:
                        logger.info(f"[Custom Stream] 💾 Cache Created: {created} tokens (Qwen/DashScope)")

                    yield {"type": "usage_metadata", "usage": usage_dict}

                if not chunk.choices:
                    continue

                choice = chunk.choices[0]
                # Emit the terminal finish reason before the empty-delta guard.
                # OpenAI-compatible endpoints send the final chunk with an empty
                # delta and finish_reason="length"; dropping it here hid the
                # truncation from every consumer, including the compaction
                # summary collector that must fail closed on a cut capsule.
                finish_event = build_finish_reason_event(getattr(choice, "finish_reason", None))
                if finish_event:
                    yield finish_event
                if not choice.delta:
                    continue
                
                delta = choice.delta

                # 첫 청크 수신 확인
                if not first_chunk_received:
                    elapsed = time.time() - start_time
                    if elapsed > first_token_timeout:
                        logger.warning(f"[Custom Stream] First token took {elapsed:.2f}s, potential timeout")
                    first_chunk_received = True

                # A transition delta can carry the tail of reasoning and the first
                # answer token together. Emit that tail before opening the answer.
                reasoning = self._merge_reasoning_chunks(
                    self._extract_reasoning_from_content_payload(getattr(delta, "content", None)),
                    ReasoningMapper.extract_reasoning(delta),
                )
                if reasoning:
                    observed_semantic_events += 1
                    if emit_reasoning_stream:
                        emitted_semantic_events += 1
                        # This reasoning came from one SSE delta chunk, not a
                        # replayable snapshot. Preserve that provenance: without
                        # it Studio treats the text as a complete thinking block
                        # and merges later rounds into the first visible row.
                        yield {"type": "thinking", "content": reasoning, "thinking_delta": True}

                safe_content = self._extract_stream_text(getattr(delta, "content", None))
                if safe_content:
                    observed_semantic_events += 1
                    emitted_semantic_events += 1
                    yield {"type": "content", "content": safe_content}
                # 4. 도구 호출
                if hasattr(delta, "tool_calls") and delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        events = tool_accumulator.process_delta(tc_delta)
                        for event in events:
                            observed_semantic_events += 1
                            emitted_semantic_events += 1
                            yield event

            # ✅ 스트림 종료 후 누락된 도구 호출 플러시 (핵심: 유실 방지)
            pending_calls = tool_accumulator.get_pending_tool_calls()
            if pending_calls:
                logger.info(f"[Custom] Flushing {len(pending_calls)} pending tool calls at stream end")
                for pending_call in pending_calls:
                    observed_semantic_events += 1
                    emitted_semantic_events += 1
                    yield pending_call

            if emitted_semantic_events == 0:
                if observed_semantic_events > 0:
                    logger.info(
                        "[Custom Stream] Upstream emitted semantic chunks but none were renderable "
                        "(likely hidden reasoning-only stream). model=%s, base_url=%s",
                        self.model,
                        self.base_url,
                    )
                    return

                logger.info(
                    "[Custom Stream] Upstream stream completed with empty response; "
                    "treating as normal no-op. model=%s, base_url=%s, chunks=%s, observed=%s",
                    self.model,
                    self.base_url,
                    total_chunk_count,
                    chunk_observations,
                )
                return

        except Exception as e:
            logger.error(f"[Custom Stream] failed: {e}", exc_info=True)

            # 에러 시에도 가능한 도구 호출 수집 시도
            try:
                pending_calls = tool_accumulator.get_pending_tool_calls()
                for pending_call in pending_calls:
                    yield pending_call
            except Exception as pending_error:
                logger.debug("[Custom Stream] pending tool-call recovery failed: %s", pending_error)
            raise

    def _build_response_metadata(
        self,
        *,
        response: Any,
        finish_reason: Any,
        tool_context_trace: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Assistant metadata for a non-streaming custom response.

        Carries the observed usage and the provider-native tool footprint so the
        execution layer can meter the call and render the footprint panel.
        """
        metadata: dict[str, Any] = {}
        if finish_reason is not None:
            metadata["finish_reason"] = finish_reason

        usage_dict = self._extract_usage_dict(getattr(response, "usage", None))
        if usage_dict:
            metadata["usage"] = usage_dict

        if self._tool_context_trace_has_applied_payload(tool_context_trace):
            metadata["tool_context_trace"] = tool_context_trace

        return metadata

    @staticmethod
    def _tool_context_trace_has_applied_payload(trace: dict[str, Any] | None) -> bool:
        return isinstance(trace, dict) and bool(trace.get("applied"))

    def _build_tool_context_trace(self, request_kwargs: dict[str, Any], *, conversion_path: str) -> dict[str, Any]:
        """Ledger for the tools payload this OpenAI-compatible transport actually sends.

        Mirrors the OpenAI/Anthropic/Google contract so the Studio footprint panel
        reports the real request instead of degrading to a segment estimate.
        ``extra_body.tools`` is checked first because the SDK applies it as the final
        wire override, which is also what ``get_prompt_tools_payload`` reports.
        """
        return build_provider_tool_context_trace_from_request(
            provider=self.get_provider_name(),
            provider_variant="custom_chat_completions",
            model_name=self.model,
            request_payload=request_kwargs,
            candidate_paths=(("extra_body", "tools"), ("tools",)),
            conversion_path=conversion_path,
        )

    def get_prompt_tools_payload(self, messages: list[Message], *, streaming: bool = True) -> Any:
        # SDK extra_body is the final wire override, including explicit [].
        extra = self._get_extra_config("extra_body")
        if "tools" in extra:
            return extra["tools"]
        return super().get_prompt_tools_payload(messages, streaming=streaming)

    def bind_tools(self, tools: list[dict[str, Any]]):
        """도구 바인딩"""
        if not self.supports_tools():
            logger.warning("[Custom] This custom API does not support tools")
            return self

        if self.config is None:
            self.config = {}
        self.config["tools"] = tools
        return self

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        """UTCP 도구를 OpenAI 형식으로 변환"""
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return {}

        return {
            "type": "function",
            "function": {
                "name": utcp_tool.get("name", ""),
                "description": utcp_tool.get("description", ""),
                "parameters": utcp_tool.get("inputs", {"type": "object", "properties": {}, "required": []}),
            },
        }

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        """응답에서 도구 호출 추출"""
        if hasattr(response, "choices") and response.choices:
            msg = response.choices[0].message
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                return [
                    {"id": tc.id, "name": tc.function.name, "args": json.loads(tc.function.arguments)}
                    for tc in msg.tool_calls
                ]
        return None

    @staticmethod
    def _stringify_tool_content_for_chat(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content

        sanitized = sanitize_multimodal_payload(content, max_text_len=None)
        return summarize_tool_result(sanitized, max_len=None)

    def _convert_messages_for_api(self, messages: list[Any]) -> list[dict[str, Any]]:
        normalized_messages: list[Any] = []
        for message in messages:
            if getattr(message, "role", None) != "tool":
                normalized_messages.append(message)
                continue

            content = getattr(message, "content", None)
            if isinstance(content, str):
                normalized_messages.append(message)
                continue

            if tool_result_content_has_media_part(content):
                # Media-bearing tool results stay structured so the generated
                # image is visible to the model at this exact tool-result
                # position. The formatter emits provider-legal text/image parts
                # and demotes anything the wire cannot carry.
                normalized_messages.append(message)
                continue

            normalized_messages.append(
                Message(
                    role="tool",
                    content=self._stringify_tool_content_for_chat(content),
                    tool_calls=copy.deepcopy(getattr(message, "tool_calls", None)),
                    tool_call_id=getattr(message, "tool_call_id", None),
                    name=getattr(message, "name", None),
                    metadata=copy.deepcopy(getattr(message, "metadata", None)),
                )
            )

        # Provider-reserved special tokens (chat-template placeholders such as
        # the image marker) are not interoperable text: a strict endpoint rejects
        # the whole request with HTTP 400 and, because the string is persisted in
        # history, every later turn fails the same way. Strip the spelling at the
        # wire boundary; structured image parts are untouched.
        return sanitize_wire_messages(
            self.formatter.format_messages(normalized_messages)
        )

    # supports_streaming, supports_tools, supports_vision은 base 클래스에서 config 기반으로 처리됨
