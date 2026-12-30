"""Moonshot AI Kimi Chat Completions provider.

The provider owns Kimi-specific request normalization on top of the OpenAI-compatible
Chat Completions transport.  Current Kimi models have stricter parameter contracts
than generic OpenAI-compatible endpoints, so request construction is deliberately
model-aware and shared by streaming and non-streaming invocation paths.

Official references:
- https://platform.kimi.ai/docs/api/chat
- https://platform.kimi.ai/docs/guide/multi-turn-chat
- https://platform.kimi.ai/docs/guide/utilize-the-streaming-output-feature-of-kimi-api
- https://platform.kimi.ai/docs/api/models-overview
- https://platform.kimi.ai/docs/guide/use-kimi-k2-thinking-model
- https://platform.kimi.ai/docs/guide/use-thinking-effort
- https://platform.kimi.ai/docs/guide/response_format
- https://platform.kimi.ai/docs/guide/use-partial-mode-feature-of-kimi-api
- https://platform.kimi.ai/docs/guide/use-context-caching-feature-of-kimi-api
- https://platform.kimi.ai/docs/guide/use-tool-choice
- https://platform.kimi.ai/docs/guide/use-dynamic-tool-loading
- https://platform.kimi.ai/docs/guide/auto-reconnect
- https://platform.kimi.ai/docs/api/errors
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import urlparse

from kait_os_main.utils.json_utils import clone_json_value

try:
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient
except Exception:  # pragma: no cover - optional dependency in minimal test envs
    AsyncOpenAI = None  # type: ignore[assignment]
    DefaultAsyncHttpxClient = None  # type: ignore[assignment]

from ...base import BaseLLMProvider, SemanticStablePrefixHint
from ...message import Message
from ...utils import (
    APIKeyManager,
    ClientPool,
    ToolCallAccumulator,
    make_pool_key,
    resolve_streaming_tool_names,
    sanitize_tool_schema_for_model,
    shared_verify_context,
)
from ..common import (
    build_dedup_thinking_event,
    build_finish_reason_event,
    build_finish_reason_metadata,
    build_openai_compat_assistant_content,
    extract_reasoning_content_from_message,
    parse_openai_message_tool_calls,
)

logger = logging.getLogger(__name__)

_client_pool: ClientPool[Any] = ClientPool("kimi")

MOONSHOT_BASE_URL = "https://api.moonshot.ai/v1"

KIMI_K3_MODELS = {"kimi-k3"}
KIMI_K27_MODELS = {"kimi-k2.7-code", "kimi-k2.7-code-highspeed"}
KIMI_K26_MODELS = {"kimi-k2.6"}
KIMI_K25_MODELS = {"kimi-k2.5"}
MOONSHOT_V1_MODELS = {
    "moonshot-v1-8k",
    "moonshot-v1-32k",
    "moonshot-v1-128k",
    "moonshot-v1-8k-vision-preview",
    "moonshot-v1-32k-vision-preview",
    "moonshot-v1-128k-vision-preview",
}
_FIXED_SAMPLING_KIMI_MODELS = KIMI_K3_MODELS | KIMI_K27_MODELS | KIMI_K26_MODELS | KIMI_K25_MODELS
_REASONING_REPLAY_MODELS = _FIXED_SAMPLING_KIMI_MODELS
_PARTIAL_MODE_MODELS = KIMI_K3_MODELS | KIMI_K26_MODELS | KIMI_K25_MODELS
_DEFAULT_MAX_RETRIES = 2
_MAX_CONFIGURED_RETRIES = 99


class KimiProvider(BaseLLMProvider):
    """Moonshot AI Kimi provider using the OpenAI-compatible chat endpoint."""

    def __init__(self, model: str, api_key: str | None = None, config: dict[str, Any] | None = None):
        super().__init__(model, api_key, config)

        if AsyncOpenAI is None:
            raise RuntimeError("KimiProvider requires the `openai` package (pip install openai).")

        cfg = self.config or {}
        resolved_api_key = (
            APIKeyManager.get_api_key_sync("kimi", api_key)
            or (cfg.get("api_key") if isinstance(cfg.get("api_key"), str) else None)
        )
        if not resolved_api_key:
            import os

            resolved_api_key = os.getenv("MOONSHOT_API_KEY") or os.getenv("KIMI_API_KEY")
        if not resolved_api_key:
            raise ValueError("Kimi API key is required")
        base_url = str(cfg.get("base_url") or MOONSHOT_BASE_URL).strip().rstrip("/")
        self.max_retries = self._resolve_max_retries(cfg.get("max_retries"))
        self.api_key = resolved_api_key
        self.base_url = base_url
        self.formatter = self._init_formatter("openai", provider_config=cfg, base_url=base_url)

        # Retry policy changes transport behavior and therefore belongs in the
        # pooled-client identity. Otherwise two providers using the same key and
        # endpoint but different retry budgets would silently share one policy.
        pool_key = make_pool_key(resolved_api_key, base_url, self.max_retries)

        def create_client():
            # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
            return AsyncOpenAI(
                api_key=resolved_api_key,
                base_url=base_url,
                max_retries=self.max_retries,
                http_client=DefaultAsyncHttpxClient(verify=shared_verify_context()),
            )

        self.client = _client_pool.get_or_create(pool_key, create_client)
        self._last_reasoning_content: str | None = None

        logger.info(
            "[Kimi] Initialized provider: model=%s, base_url=%s, reasoning_model=%s",
            model,
            base_url,
            self._is_thinking_model(),
        )

    def _normalized_model(self) -> str:
        return str(self.model or "").strip().lower()

    def _config_dict(self) -> dict[str, Any]:
        return self.config if isinstance(self.config, dict) else {}

    def _supports_semantic_stable_prefix_hint(self) -> bool:
        if not self.supports_capability("text") or not self.api_key:
            return False

        cfg = self._config_dict()
        auth_mode = str(cfg.get("auth_mode") or "api_key").strip().lower()
        if auth_mode != "api_key" or self.bearer_token:
            return False
        try:
            return (urlparse(self.base_url).hostname or "").lower() == "api.moonshot.ai"
        except Exception:
            return False

    def _resolve_prompt_cache_key(self) -> str | None:
        if getattr(self, "_semantic_stable_prefix_cache_disabled", False):
            return None
        return self._strip_text(self._config_dict().get("prompt_cache_key"))

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        if self._semantic_stable_prefix_cache_opted_out():
            self._semantic_stable_prefix_cache_disabled = True
            return

        operator_key = self._resolve_prompt_cache_key()
        generated_key = getattr(self, "_semantic_stable_prefix_generated_key", None)
        if operator_key and operator_key != generated_key:
            return
        if not self._supports_semantic_stable_prefix_hint():
            return

        key = self._derive_semantic_stable_prefix_key("kimi", hint)
        if not key:
            return
        self.config["prompt_cache_key"] = key
        self._semantic_stable_prefix_generated_key = key

    @staticmethod
    def _coerce_bool_flag(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "on"}:
                return True
            if normalized in {"false", "0", "no", "off", ""}:
                return False
        return None

    def _web_search_enabled(self) -> bool:
        cfg = self._config_dict()
        explicit = self._coerce_bool_flag(cfg.get("use_web_search"))
        if explicit is not None:
            return explicit

        raw_config = cfg.get("web_search")
        if isinstance(raw_config, dict):
            nested = self._coerce_bool_flag(raw_config.get("enabled"))
            if nested is not None:
                return nested
            return bool(raw_config)
        return self._coerce_bool_flag(raw_config) is True

    @staticmethod
    def _resolve_max_retries(value: Any) -> int:
        """Resolve the bounded OpenAI-SDK transport retry budget.

        ``max_retries`` counts retries after the initial request, so 99 maps to
        the official guide's example ceiling of 100 total attempts. The SDK owns
        retryable transport/status classification, Retry-After handling, backoff,
        jitter, and cancellation propagation. Kimi Direct never wraps the SSE
        iteration in a second replay loop, because deltas may already be visible.
        """
        if value is None:
            return _DEFAULT_MAX_RETRIES
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Kimi max_retries must be an integer between 0 and 99")
        if not 0 <= value <= _MAX_CONFIGURED_RETRIES:
            raise ValueError("Kimi max_retries must be an integer between 0 and 99")
        return value

    @staticmethod
    def _is_web_search_builtin_declaration(tool: Any) -> bool:
        if not isinstance(tool, dict) or tool.get("type") != "builtin_function":
            return False
        function = tool.get("function")
        return isinstance(function, dict) and function.get("name") == "$web_search"

    def _web_search_builtin_marker(self, tool_name: Any) -> dict[str, str] | None:
        if tool_name != "$web_search":
            return None
        raw_tools = self._config_dict().get("tools")
        declared = isinstance(raw_tools, list) and any(
            self._is_web_search_builtin_declaration(tool) for tool in raw_tools
        )
        if not declared and not self._web_search_enabled():
            return None
        return {
            "provider": "kimi",
            "type": "builtin_function",
            "name": "$web_search",
            "result_mode": "arguments_echo",
        }

    def _mark_declared_provider_builtin_call(self, tool_call: dict[str, Any]) -> dict[str, Any]:
        marker = self._web_search_builtin_marker(tool_call.get("name"))
        if marker is not None:
            tool_call["provider_builtin"] = marker
        return tool_call

    def bind_tools(self, tools: list[dict[str, Any]]):
        """Bind ordinary tools without discarding preconfigured Kimi built-ins."""
        cfg = self._config_dict()
        existing = cfg.get("tools")
        preserved = [
            clone_json_value(tool)
            for tool in existing
            if self._is_web_search_builtin_declaration(tool)
        ] if isinstance(existing, list) else []
        for tool in tools:
            if self._is_web_search_builtin_declaration(tool) and any(
                self._is_web_search_builtin_declaration(item) for item in preserved
            ):
                continue
            preserved.append(clone_json_value(tool))
        cfg["tools"] = preserved
        self.config = cfg
        return self

    @staticmethod
    def _strip_text(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    @staticmethod
    def _positive_int(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            normalized = int(value)
        except (TypeError, ValueError):
            return None
        return normalized if normalized > 0 else None

    @staticmethod
    def _get_attr_or_item(value: Any, key: str, default: Any = None) -> Any:
        if isinstance(value, dict):
            return value.get(key, default)
        return getattr(value, key, default)

    @staticmethod
    def _usage_int(value: Any) -> int:
        if isinstance(value, bool):
            return 0
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _normalize_usage(cls, usage: Any) -> dict[str, int] | None:
        if usage is None:
            return None

        prompt_tokens = cls._usage_int(cls._get_attr_or_item(usage, "prompt_tokens", 0))
        completion_tokens = cls._usage_int(cls._get_attr_or_item(usage, "completion_tokens", 0))
        total_tokens = cls._usage_int(cls._get_attr_or_item(usage, "total_tokens", 0))
        cached_tokens = cls._usage_int(cls._get_attr_or_item(usage, "cached_tokens", 0))
        if not any((prompt_tokens, completion_tokens, total_tokens, cached_tokens)):
            return None

        normalized = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }
        if cached_tokens:
            normalized["cached_tokens"] = cached_tokens
        return normalized

    @classmethod
    def _extract_stream_usage(cls, chunk: Any, choice: Any) -> dict[str, int] | None:
        # The Kimi streaming guide places usage on choices[0].usage. The
        # general Chat API page also shows an OpenAI-style top-level usage
        # example, so accept both while preferring the provider-specific shape.
        choice_usage = cls._get_attr_or_item(choice, "usage")
        return cls._normalize_usage(choice_usage) or cls._normalize_usage(
            cls._get_attr_or_item(chunk, "usage")
        )

    @staticmethod
    async def _iter_sse_data(response: Any) -> AsyncGenerator[str, None]:
        headers = getattr(response, "headers", None)
        content_type = headers.get("content-type") if hasattr(headers, "get") else None
        if content_type and "text/event-stream" not in str(content_type).lower():
            raise RuntimeError(f"Kimi streaming response is not SSE: Content-Type={content_type!r}")

        data_lines: list[str] = []
        async for raw_line in response.iter_lines():
            line = str(raw_line).rstrip("\r")
            if not line:
                if data_lines:
                    yield "\n".join(data_lines)
                    data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data = line[5:]
                if data.startswith(" "):
                    data = data[1:]
                data_lines.append(data)

        if data_lines:
            yield "\n".join(data_lines)

    def _raw_thinking_config(self) -> dict[str, Any] | None:
        cfg = self._config_dict()
        candidate = cfg.get("thinking")
        if not isinstance(candidate, dict):
            reasoning = cfg.get("reasoning")
            if isinstance(reasoning, dict):
                nested = reasoning.get("thinking")
                candidate = nested if isinstance(nested, dict) else reasoning
        if not isinstance(candidate, dict):
            extra_body = cfg.get("extra_body")
            if isinstance(extra_body, dict) and isinstance(extra_body.get("thinking"), dict):
                candidate = extra_body["thinking"]
        return clone_json_value(candidate) if isinstance(candidate, dict) else None

    def _normalize_thinking_config(self) -> dict[str, Any] | None:
        model = self._normalized_model()
        raw = self._raw_thinking_config()

        if model in KIMI_K3_MODELS or model in MOONSHOT_V1_MODELS:
            return None

        if model in KIMI_K27_MODELS:
            if raw is not None:
                logger.warning(
                    "[Kimi] Ignoring explicit thinking configuration for %s; thinking and Preserved Thinking are always on",
                    model,
                )
            return None

        if model in KIMI_K26_MODELS:
            if raw is None:
                return None
            thinking_type = str(raw.get("type") or "enabled").strip().lower()
            if thinking_type not in {"enabled", "disabled"}:
                logger.warning("[Kimi] Ignoring invalid thinking.type=%r for %s", raw.get("type"), model)
                thinking_type = "enabled"
            normalized: dict[str, Any] = {"type": thinking_type}
            if thinking_type == "enabled" and raw.get("keep") == "all":
                normalized["keep"] = "all"
            elif raw.get("keep") not in {None, "all"}:
                logger.warning("[Kimi] Ignoring invalid thinking.keep=%r for %s", raw.get("keep"), model)
            return normalized

        if model in KIMI_K25_MODELS:
            if raw is None:
                return None
            thinking_type = str(raw.get("type") or "enabled").strip().lower()
            if thinking_type not in {"enabled", "disabled"}:
                logger.warning("[Kimi] Ignoring invalid thinking.type=%r for %s", raw.get("type"), model)
                thinking_type = "enabled"
            if raw.get("keep") is not None:
                logger.warning("[Kimi] kimi-k2.5 does not support thinking.keep; dropping it")
            return {"type": thinking_type}

        return raw

    def _is_thinking_model(self) -> bool:
        model = self._normalized_model()
        if model in KIMI_K3_MODELS | KIMI_K27_MODELS:
            return True
        if model in KIMI_K26_MODELS | KIMI_K25_MODELS:
            thinking = self._normalize_thinking_config()
            return not (thinking and thinking.get("type") == "disabled")
        return "thinking" in model

    def _preserves_historical_reasoning(self) -> bool:
        model = self._normalized_model()
        if model in KIMI_K3_MODELS | KIMI_K27_MODELS:
            return True
        if model in KIMI_K26_MODELS:
            thinking = self._normalize_thinking_config()
            return bool(
                self._is_thinking_model()
                and thinking
                and thinking.get("keep") == "all"
            )
        return False

    def _should_replay_reasoning(
        self,
        message: Message,
        *,
        message_index: int,
        current_task_start: int,
    ) -> bool:
        model = self._normalized_model()
        if model not in _REASONING_REPLAY_MODELS or not self._is_thinking_model():
            return False
        if self._preserves_historical_reasoning():
            return True
        return message_index > current_task_start and bool(message.tool_calls)

    def _extract_reasoning_content(self, message_obj: Any) -> str | None:
        reasoning = getattr(message_obj, "reasoning_content", None)
        if isinstance(reasoning, str) and reasoning:
            self._last_reasoning_content = reasoning
            return reasoning
        return None

    def get_last_reasoning_content(self) -> str | None:
        return self._last_reasoning_content

    def clear_reasoning_content(self) -> None:
        self._last_reasoning_content = None

    @staticmethod
    def _moonshot_file_url(*candidates: Any) -> str | None:
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                normalized = candidate.strip()
                if normalized.startswith("ms://"):
                    return normalized
                if normalized.startswith("file-"):
                    return f"ms://{normalized}"
        return None

    @classmethod
    def _normalize_kimi_image_url(cls, value: Any) -> str | None:
        """Allow only Kimi-supported inline data or Moonshot file references."""
        if not isinstance(value, str) or not value.strip():
            return None
        normalized = value.strip()
        if normalized.lower().startswith("data:"):
            return normalized
        return cls._moonshot_file_url(normalized)

    @staticmethod
    def _kimi_attachment_text_part(part: dict[str, Any]) -> dict[str, str]:
        """Project a non-native attachment into provider-safe text context.

        Kimi Chat content arrays accept text/image_url/video_url parts only. General
        files are handled by extracting their content before the Chat request, not by
        sending a ``type=file`` content part. KAIT's multimodal preflight already
        records parser output as ``parsed_text``; preserve that semantic content while
        keeping attachment metadata compact and excluding binary/base64 payloads.
        """
        parsed_text = part.get("parsed_text")
        filename = next(
            (
                value.strip()
                for value in (
                    part.get("filename"),
                    part.get("file_name"),
                    part.get("name"),
                )
                if isinstance(value, str) and value.strip()
            ),
            None,
        )
        if isinstance(parsed_text, str) and parsed_text.strip():
            label = f"[attachment: {filename}]\n" if filename else "[attachment]\n"
            return {"type": "text", "text": label + parsed_text.strip()}

        metadata: dict[str, Any] = {
            "type": "historical_attachment",
            "attachment_type": "file",
        }
        for source_key, target_key in (
            ("filename", "filename"),
            ("file_name", "filename"),
            ("mime_type", "mime_type"),
            ("mime", "mime_type"),
            ("file_id", "file_id"),
            ("attachment_id", "attachment_id"),
            ("file_url", "reference"),
            ("url", "reference"),
            ("reference", "reference"),
            ("status", "parse_status"),
            ("error", "parse_error"),
        ):
            value = part.get(source_key)
            if target_key not in metadata and isinstance(value, str) and value.strip():
                metadata[target_key] = value.strip()

        return {
            "type": "text",
            "text": "[historical_attachment]\n"
            + json.dumps(metadata, ensure_ascii=False, sort_keys=True),
        }

    @staticmethod
    def _validate_kimi_wire_messages(payloads: list[dict[str, Any]]) -> None:
        allowed_types = {"text", "image_url", "video_url"}
        for message_index, payload in enumerate(payloads):
            content = payload.get("content")
            if not isinstance(content, list):
                continue
            for part_index, part in enumerate(content):
                part_type = (
                    str(part.get("type") or "").strip().lower()
                    if isinstance(part, dict)
                    else ""
                )
                if part_type not in allowed_types:
                    raise ValueError(
                        "Kimi provider-bound content normalization produced an unsupported "
                        f"part at message {message_index}, content index {part_index}: "
                        f"type={part_type or type(part).__name__!r}"
                    )

    @staticmethod
    def _project_kimi_wire_content(payload: dict[str, Any]) -> None:
        """Remove internal assistant blocks after their provider fields are owned."""
        if str(payload.get("role") or "").strip().lower() != "assistant":
            return
        content = payload.get("content")
        if not isinstance(content, list):
            return

        has_tool_calls = isinstance(payload.get("tool_calls"), list) and bool(
            payload["tool_calls"]
        )
        projected: list[Any] = []
        for part in content:
            part_type = (
                str(part.get("type") or "").strip().lower()
                if isinstance(part, dict)
                else ""
            )
            if part_type in {"thinking", "reasoning"}:
                continue
            if part_type == "tool_use" and has_tool_calls:
                continue
            projected.append(part)
        payload["content"] = projected

    def _normalize_kimi_content(self, content: Any) -> Any:
        if not isinstance(content, list):
            return content

        normalized_parts: list[Any] = []
        for part in content:
            if isinstance(part, str):
                normalized_parts.append({"type": "text", "text": part})
                continue
            if not isinstance(part, dict):
                normalized_parts.append(part)
                continue

            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {"text", "input_text", "output_text", "summary_text"}:
                text = part.get("text")
                if isinstance(text, str):
                    normalized_parts.append({"type": "text", "text": text})
                continue

            if part_type in {"video", "video_url"}:
                raw_video = part.get("video_url") or part.get("video")
                video_payload = raw_video if isinstance(raw_video, dict) else {}
                direct_url = raw_video if isinstance(raw_video, str) else video_payload.get("url")
                file_url = self._moonshot_file_url(
                    part.get("file_id"),
                    video_payload.get("file_id"),
                    direct_url,
                )
                if file_url:
                    normalized_parts.append({"type": "video_url", "video_url": {"url": file_url}})
                else:
                    logger.warning(
                        "[Kimi] Dropping video part without a Moonshot file reference; upload it first and use ms://<file-id>"
                    )
                continue

            if part_type == "image_url":
                raw_image_payload = part.get("image_url")
                if isinstance(raw_image_payload, str):
                    image_payload: dict[str, Any] = {"url": raw_image_payload}
                else:
                    image_payload = (
                        clone_json_value(raw_image_payload)
                        if isinstance(raw_image_payload, dict)
                        else {}
                    )
                normalized_url = self._normalize_kimi_image_url(image_payload.get("url"))
                if normalized_url is None:
                    normalized_url = self._moonshot_file_url(part.get("file_id"), image_payload.get("file_id"))
                if normalized_url is None:
                    logger.warning(
                        "[Kimi] Dropping image_url part without base64 data or a Moonshot ms:// file reference"
                    )
                    continue
                image_payload["url"] = normalized_url
                normalized_part = clone_json_value(part)
                normalized_part["image_url"] = image_payload
                normalized_parts.append(normalized_part)
                continue

            if part_type == "image":
                source = part.get("source")
                source = clone_json_value(source) if isinstance(source, dict) else {}
                if source.get("type") != "base64":
                    normalized_url = self._normalize_kimi_image_url(source.get("url"))
                    if normalized_url is None:
                        normalized_url = self._moonshot_file_url(part.get("file_id"), source.get("file_id"))
                    if normalized_url is None:
                        logger.warning(
                            "[Kimi] Dropping image part without base64 data or a Moonshot ms:// file reference"
                        )
                        continue
                    source["url"] = normalized_url
                normalized_part = clone_json_value(part)
                normalized_part["source"] = source
                normalized_parts.append(normalized_part)
                continue

            if part_type in {"thinking", "tool_use", "tool_result"}:
                # The shared OpenAI-compatible formatter owns reasoning omission and
                # assistant tool-call synthesis before the provider wire boundary.
                normalized_parts.append(clone_json_value(part))
                continue

            if part_type in {"file", "input_file", "document", "inline_data"}:
                normalized_parts.append(self._kimi_attachment_text_part(part))
                continue

            if not part_type and isinstance(part.get("parsed_text"), str):
                normalized_parts.append(self._kimi_attachment_text_part(part))
                continue

            # Preserve unexpected internal parts until the final provider-bound
            # validator so contract drift fails locally instead of being silently
            # rewritten into misleading attachment metadata.
            normalized_parts.append(clone_json_value(part))

        return normalized_parts

    @staticmethod
    def _is_partial_message(message: Message) -> bool:
        metadata = message.metadata if isinstance(message.metadata, dict) else {}
        return metadata.get("kimi_partial") is True or metadata.get("partial") is True


    @staticmethod
    def _merge_moonshot_schema_constraints(
        base: dict[str, Any],
        incoming: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge two conjunctive MFJS schema fragments without weakening them."""
        merged = clone_json_value(base)
        for key, value in incoming.items():
            if key in {"description", "title"}:
                merged.setdefault(key, clone_json_value(value))
                continue
            if key == "required":
                existing_required = merged.get("required")
                required: list[Any] = list(existing_required) if isinstance(existing_required, list) else []
                if isinstance(value, list):
                    for item in value:
                        if item not in required:
                            required.append(clone_json_value(item))
                if required:
                    merged["required"] = required
                continue
            if key == "properties" and isinstance(value, dict):
                existing_properties = merged.get("properties")
                properties = (
                    clone_json_value(existing_properties)
                    if isinstance(existing_properties, dict)
                    else {}
                )
                for property_name, property_schema in value.items():
                    if property_name in properties and properties[property_name] != property_schema:
                        raise ValueError(
                            "Kimi MFJS projection cannot merge conflicting property schemas "
                            f"for {property_name!r}"
                        )
                    properties[property_name] = clone_json_value(property_schema)
                merged["properties"] = properties
                continue
            if key == "additionalProperties" and isinstance(value, bool):
                existing = merged.get("additionalProperties")
                if isinstance(existing, bool):
                    merged[key] = existing and value
                else:
                    merged[key] = value
                continue
            if key not in merged:
                merged[key] = clone_json_value(value)
                continue
            if merged[key] != value:
                raise ValueError(
                    "Kimi MFJS projection cannot preserve conflicting schema constraint "
                    f"{key!r}"
                )
        return merged

    @staticmethod
    def _moonshot_schema_alternatives(schema: dict[str, Any]) -> list[dict[str, Any]]:
        structural_keys = set(schema) - {"description", "title"}
        branches = schema.get("anyOf")
        if structural_keys == {"anyOf"} and isinstance(branches, list):
            alternatives: list[dict[str, Any]] = []
            for branch in branches:
                if not isinstance(branch, dict):
                    raise ValueError("Kimi MFJS anyOf branches must be schema objects")
                alternatives.append(clone_json_value(branch))
            return alternatives
        return [clone_json_value(schema)]

    @staticmethod
    def _project_moonshot_tool_schema(schema: Any) -> Any:
        """Recursively project a sanitized schema into Moonshot's MFJS subset."""
        if isinstance(schema, list):
            return [KimiProvider._project_moonshot_tool_schema(item) for item in schema]
        if not isinstance(schema, dict):
            return schema

        annotations = {
            key: clone_json_value(schema[key])
            for key in ("description", "title")
            if key in schema
        }
        base: dict[str, Any] = {}
        for key, value in schema.items():
            if key in {"description", "title", "oneOf", "anyOf", "allOf"}:
                continue
            if key == "properties" and isinstance(value, dict):
                base[key] = {
                    property_name: KimiProvider._project_moonshot_tool_schema(property_schema)
                    for property_name, property_schema in value.items()
                }
            elif key == "$defs" and isinstance(value, dict):
                base[key] = {
                    definition_name: KimiProvider._project_moonshot_tool_schema(definition_schema)
                    for definition_name, definition_schema in value.items()
                }
            elif key in {"items", "additionalProperties"} and isinstance(value, dict):
                base[key] = KimiProvider._project_moonshot_tool_schema(value)
            else:
                base[key] = clone_json_value(value)

        constraint_groups: list[list[dict[str, Any]]] = []
        raw_all_of = schema.get("allOf")
        if isinstance(raw_all_of, list):
            for branch in raw_all_of:
                if not isinstance(branch, dict):
                    raise ValueError("Kimi MFJS allOf branches must be schema objects")
                projected = KimiProvider._project_moonshot_tool_schema(branch)
                if not isinstance(projected, dict):
                    raise ValueError("Kimi MFJS allOf branches must project to schema objects")
                constraint_groups.append(KimiProvider._moonshot_schema_alternatives(projected))

        for combiner in ("oneOf", "anyOf"):
            raw_branches = schema.get(combiner)
            if raw_branches is None:
                continue
            if not isinstance(raw_branches, list) or not raw_branches:
                raise ValueError(f"Kimi MFJS {combiner} must contain schema objects")
            alternatives: list[dict[str, Any]] = []
            for branch in raw_branches:
                if not isinstance(branch, dict):
                    raise ValueError(f"Kimi MFJS {combiner} branches must be schema objects")
                projected = KimiProvider._project_moonshot_tool_schema(branch)
                if not isinstance(projected, dict):
                    raise ValueError(f"Kimi MFJS {combiner} branches must project to schema objects")
                alternatives.extend(KimiProvider._moonshot_schema_alternatives(projected))
            constraint_groups.append(alternatives)

        if not constraint_groups:
            base.update(annotations)
            return base

        combinations: list[dict[str, Any]] = [base]
        for alternatives in constraint_groups:
            expanded: list[dict[str, Any]] = []
            for combination in combinations:
                for alternative in alternatives:
                    expanded.append(
                        KimiProvider._merge_moonshot_schema_constraints(
                            combination,
                            alternative,
                        )
                    )
            combinations = expanded

        if len(combinations) > 10:
            raise ValueError(
                "Kimi MFJS projection exceeds Moonshot's 10-branch anyOf limit"
            )
        return {**annotations, "anyOf": combinations}

    @staticmethod
    def _normalize_moonshot_tool_schema(schema: Any) -> Any:
        """Project one function-parameter schema into provider-local MFJS.

        The shared sanitizer remains the cross-provider owner for unsafe keyword
        removal and reference expansion. Kimi then converts unsupported
        ``oneOf``/``allOf`` plus sibling constraints into self-contained
        ``anyOf`` branches. Multiple combiners are distributed as a Cartesian
        product so their conjunction is retained; unsupported exact-one
        exclusivity is left to the runtime tool handler's argument validation.
        """
        sanitized = sanitize_tool_schema_for_model(
            schema if isinstance(schema, dict) else None
        )
        return KimiProvider._project_moonshot_tool_schema(sanitized)

    @staticmethod
    def _normalize_moonshot_function_tool(raw_tool: dict[str, Any]) -> dict[str, Any]:
        normalized_tool = clone_json_value(raw_tool)
        function = normalized_tool.get("function")
        if isinstance(function, dict) and isinstance(function.get("parameters"), dict):
            function["parameters"] = KimiProvider._normalize_moonshot_tool_schema(
                function["parameters"]
            )
        return normalized_tool

    @staticmethod
    def _normalize_dynamic_tool_definitions(raw_tools: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_tools, list) or not raw_tools:
            raise ValueError(
                "Kimi dynamic tool loading requires a non-empty message.tools list"
            )

        normalized_tools: list[dict[str, Any]] = []
        for index, raw_tool in enumerate(raw_tools):
            if not isinstance(raw_tool, dict) or raw_tool.get("type") != "function":
                raise ValueError(
                    f"Kimi dynamic tool declaration at index {index} must be a function tool object"
                )
            function = raw_tool.get("function")
            if not isinstance(function, dict):
                raise ValueError(
                    f"Kimi dynamic tool declaration at index {index} requires function:object"
                )
            name = function.get("name")
            description = function.get("description")
            parameters = function.get("parameters")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(
                    f"Kimi dynamic tool declaration at index {index} requires function.name"
                )
            if not isinstance(description, str):
                raise ValueError(
                    f"Kimi dynamic tool declaration at index {index} requires function.description"
                )
            if not isinstance(parameters, dict):
                raise ValueError(
                    f"Kimi dynamic tool declaration at index {index} requires function.parameters"
                )
            normalized_tools.append(KimiProvider._normalize_moonshot_function_tool(raw_tool))
        return normalized_tools

    def _apply_dynamic_tool_loading(
        self,
        messages: list[Message],
        payloads: list[dict[str, Any]],
    ) -> None:
        for index, (message, payload) in enumerate(zip(messages, payloads, strict=False)):
            raw_tools = getattr(message, "tools", None)
            if raw_tools is None:
                continue
            if self._normalized_model() not in KIMI_K3_MODELS:
                raise ValueError(
                    "Kimi dynamically loaded tools are supported only on kimi-k3"
                )
            if message.role != "system":
                raise ValueError(
                    "Kimi dynamically loaded tools require role='system'"
                )
            if message.content not in (None, []):
                raise ValueError(
                    "Kimi system messages carrying tools cannot also carry content"
                )
            if not isinstance(payload, dict):
                raise ValueError(
                    f"Kimi dynamic tool message at index {index} could not be serialized"
                )
            payload.clear()
            payload.update(
                {
                    "role": "system",
                    "tools": self._normalize_dynamic_tool_definitions(raw_tools),
                }
            )

    @staticmethod
    def _extract_partial_prefix(content: Any) -> str:
        """Serialize Kimi Partial Mode's assistant prefix without losing boundaries."""
        if isinstance(content, str):
            return content
        if content in (None, []):
            return ""
        if not isinstance(content, list):
            raise ValueError("Kimi Partial Mode assistant content must be text")

        chunks: list[str] = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
                continue
            if not isinstance(part, dict):
                raise ValueError("Kimi Partial Mode assistant content must contain text parts only")
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {"thinking", "reasoning"}:
                continue
            if part_type != "text" or not isinstance(part.get("text"), str):
                raise ValueError("Kimi Partial Mode assistant content must contain text parts only")
            chunks.append(part["text"])
        return "".join(chunks)

    def _apply_partial_mode(
        self,
        messages: list[Message],
        payloads: list[dict[str, Any]],
    ) -> set[int]:
        """Project one final assistant message into Kimi's Partial Mode shape."""
        partial_indices = [
            index for index, message in enumerate(messages) if self._is_partial_message(message)
        ]
        if not partial_indices:
            return set()
        if len(partial_indices) != 1:
            raise ValueError("Kimi Partial Mode requires exactly one partial assistant message")

        if self._normalized_model() not in _PARTIAL_MODE_MODELS:
            raise ValueError(
                "Kimi Partial Mode is documented only for kimi-k3, kimi-k2.6, and kimi-k2.5"
            )

        partial_index = partial_indices[0]
        source = messages[partial_index]
        if partial_index != len(messages) - 1 or source.role != "assistant":
            raise ValueError("Kimi Partial Mode requires the final message to have role='assistant'")
        if source.tool_calls:
            raise ValueError("Kimi Partial Mode assistant prefix cannot include tool_calls")

        payload = payloads[partial_index]
        payload["content"] = self._extract_partial_prefix(source.content)
        payload["partial"] = True
        if isinstance(source.name, str) and source.name.strip():
            payload["name"] = source.name.strip()

        reasoning_content = extract_reasoning_content_from_message(source)
        metadata = source.metadata if isinstance(source.metadata, dict) else {}
        if not reasoning_content:
            raw_reasoning = metadata.get("reasoning_content")
            if isinstance(raw_reasoning, str) and raw_reasoning:
                reasoning_content = raw_reasoning
        if reasoning_content and self._is_thinking_model():
            payload["reasoning_content"] = reasoning_content

        return {partial_index}

    def _build_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        prepared_messages: list[Message] = []
        for message in messages:
            cloned = copy.copy(message)
            cloned.content = self._normalize_kimi_content(message.content)
            prepared_messages.append(cloned)

        formatter = getattr(self, "formatter", None)
        if formatter is not None:
            result = formatter.format_messages(prepared_messages)
        else:
            result = []
            for message in prepared_messages:
                payload = message.to_dict(provider="openai")
                payload.pop("metadata", None)
                payload.pop("is_error", None)
                result.append(payload)

        self._apply_dynamic_tool_loading(prepared_messages, result)
        partial_indices = self._apply_partial_mode(prepared_messages, result)
        current_task_start = max(
            (index for index, message in enumerate(prepared_messages) if message.role == "user"),
            default=-1,
        )
        for index, (source, payload) in enumerate(zip(prepared_messages, result, strict=False)):
            if source.role != "assistant" or not isinstance(payload, dict):
                continue
            if index in partial_indices:
                continue
            if not self._should_replay_reasoning(
                source,
                message_index=index,
                current_task_start=current_task_start,
            ):
                continue
            reasoning_content = extract_reasoning_content_from_message(source)
            if reasoning_content:
                payload["reasoning_content"] = reasoning_content
            elif self._last_reasoning_content and payload.get("tool_calls"):
                payload["reasoning_content"] = self._last_reasoning_content

        for payload in result:
            if isinstance(payload, dict):
                self._project_kimi_wire_content(payload)
        self._validate_kimi_wire_messages(result)
        return result

    def get_prompt_tools_payload(self, messages: list[Message], *, streaming: bool = True) -> Any:
        tools = list(self._build_native_tools() or [])
        # K3 dynamic declarations really are transmitted in system messages,
        # unlike Message.tools on the other providers. Count each shipped lane.
        for message in messages:
            raw = getattr(message, "tools", None)
            if raw is not None:
                tools.extend(self._normalize_dynamic_tool_definitions(raw))
        return tools or None

    def _build_native_tools(self) -> list[dict[str, Any]] | None:
        cfg = self._config_dict()
        raw_tools = cfg.get("tools")
        configured_tools = raw_tools if isinstance(raw_tools, list) else []
        tools = [self._convert_utcp_to_native(tool) for tool in configured_tools]
        native_tools = [tool for tool in tools if tool]
        if self._web_search_enabled() and not any(
            self._is_web_search_builtin_declaration(tool) for tool in native_tools
        ):
            native_tools.insert(0, {"type": "builtin_function", "function": {"name": "$web_search"}})
        return native_tools or None

    def _resolve_max_completion_tokens(self) -> int | None:
        cfg = self._config_dict()
        for key in ("max_completion_tokens", "max_tokens", "max_output_tokens"):
            value = self._positive_int(cfg.get(key))
            if value is not None:
                return value
        return None

    def _resolve_tool_choice(self, tools: list[dict[str, Any]] | None) -> Any:
        """Validate Kimi's request-scoped tool selection contract.

        Omitted ``tool_choice`` remains the provider default (``auto``). Explicit
        force modes fail closed when the selected model/request cannot honor
        them instead of silently changing caller intent.
        """
        cfg = self._config_dict()
        tool_choice = cfg.get("tool_choice")
        if tool_choice is None:
            return None

        model = self._normalized_model()
        thinking_enabled = self._is_thinking_model()
        callable_tools = [tool for tool in (tools or []) if isinstance(tool, dict)]

        if isinstance(tool_choice, str):
            normalized = tool_choice.strip().lower()
            if normalized not in {"auto", "none", "required"}:
                raise ValueError(
                    "Kimi tool_choice must be 'auto', 'none', 'required', or a specific function object"
                )
            if normalized in {"auto", "none"}:
                # Without declarations these choices have no effect and some
                # OpenAI-compatible servers reject the orphan request field.
                return normalized if callable_tools else None
            if not callable_tools:
                raise ValueError("Kimi tool_choice='required' requires at least one callable tool")
            if model in KIMI_K27_MODELS | KIMI_K26_MODELS:
                raise ValueError(f"Kimi model {model} does not support tool_choice='required'")
            if model in KIMI_K25_MODELS and thinking_enabled:
                raise ValueError("Kimi tool_choice='required' is incompatible with thinking on kimi-k2.5")
            return normalized

        if not isinstance(tool_choice, dict):
            raise ValueError(
                "Kimi tool_choice must be 'auto', 'none', 'required', or a specific function object"
            )
        if thinking_enabled:
            raise ValueError(
                f"Kimi specific tool_choice is incompatible with thinking enabled for {model}"
            )
        if not callable_tools:
            raise ValueError("Kimi specific tool_choice requires at least one callable tool")

        function = tool_choice.get("function")
        if tool_choice.get("type") != "function" or not isinstance(function, dict):
            raise ValueError(
                "Kimi specific tool_choice must use {'type':'function','function':{'name':...}}"
            )
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Kimi specific tool_choice requires function.name")
        normalized_name = name.strip()
        declared_names = {
            str(candidate.get("function", {}).get("name") or "").strip()
            for candidate in callable_tools
            if candidate.get("type") == "function" and isinstance(candidate.get("function"), dict)
        }
        if normalized_name not in declared_names:
            raise ValueError(
                f"Kimi specific tool_choice function {normalized_name!r} is not present in tools"
            )
        return {"type": "function", "function": {"name": normalized_name}}

    def _apply_reasoning_config(self, kwargs: dict[str, Any]) -> None:
        cfg = self._config_dict()
        model = self._normalized_model()

        if model in KIMI_K3_MODELS:
            requested = self._strip_text(cfg.get("reasoning_effort"))
            normalized = requested.lower() if requested else "max"
            if normalized not in {"low", "high", "max"}:
                logger.warning(
                    "[Kimi] Invalid reasoning_effort=%r for kimi-k3; using the documented default 'max'",
                    requested,
                )
                normalized = "max"
            kwargs["reasoning_effort"] = normalized
            return

        thinking = self._normalize_thinking_config()
        if thinking is None:
            return
        extra_body = kwargs.setdefault("extra_body", {})
        extra_body["thinking"] = thinking

    def _apply_structured_output(self, kwargs: dict[str, Any]) -> None:
        """Apply schema-constrained output or pass through Kimi JSON Mode.

        KAIT-owned ``response_schema`` takes precedence and maps to Kimi's
        ``json_schema`` Structured Output contract. Otherwise the configured
        response_format object is passed through unchanged, including the
        official ``{"type": "json_object"}`` JSON Mode shape. Response content
        remains a serialized string; parsing belongs to the caller after it has
        checked finish metadata for truncation.
        """
        response_schema = getattr(self, "response_schema", None)
        model_supports = getattr(self, "_model_supports", None)
        if response_schema and isinstance(model_supports, list) and "structured_outputs" in model_supports:
            strict = self._config_dict().get("structured_output_strict", True)
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "kait_response",
                    "strict": bool(strict),
                    "schema": response_schema,
                },
            }
            return

        configured_format = self._config_dict().get("response_format")
        if isinstance(configured_format, dict):
            kwargs["response_format"] = clone_json_value(configured_format)

    def _build_request_kwargs(self, messages: list[Message], *, stream: bool) -> dict[str, Any]:
        cfg = self._config_dict()
        tools = self._build_native_tools()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": self._build_messages(messages),
        }
        if stream:
            kwargs["stream"] = True

        max_completion_tokens = self._resolve_max_completion_tokens()
        if max_completion_tokens is not None:
            kwargs["max_completion_tokens"] = max_completion_tokens

        tool_choice = self._resolve_tool_choice(tools)
        if tools:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice

        # Kimi context caching is automatic and does not require cache creation,
        # cache IDs, or TTL management. The Chat API separately exposes this
        # optional stable request hint for agent/session cache-hit optimization.
        prompt_cache_key = self._resolve_prompt_cache_key()
        if prompt_cache_key:
            kwargs["prompt_cache_key"] = prompt_cache_key

        safety_identifier = self._strip_text(cfg.get("safety_identifier"))
        if safety_identifier:
            kwargs["safety_identifier"] = safety_identifier

        stop = cfg.get("stop")
        if isinstance(stop, str) or isinstance(stop, list):
            kwargs["stop"] = clone_json_value(stop)

        if stream and isinstance(cfg.get("stream_options"), dict):
            kwargs["stream_options"] = clone_json_value(cfg["stream_options"])

        model = self._normalized_model()
        if model in MOONSHOT_V1_MODELS:
            for key in ("temperature", "top_p", "n", "presence_penalty", "frequency_penalty"):
                if cfg.get(key) is not None:
                    kwargs[key] = cfg[key]
        elif model in _FIXED_SAMPLING_KIMI_MODELS:
            configured_sampling = [
                key
                for key in ("temperature", "top_p", "n", "presence_penalty", "frequency_penalty")
                if cfg.get(key) is not None
            ]
            if configured_sampling:
                logger.debug(
                    "[Kimi] Omitting fixed sampling parameters for %s: %s",
                    model,
                    ", ".join(configured_sampling),
                )

        user_extra_body = cfg.get("extra_body")
        if isinstance(user_extra_body, dict):
            extra_body = kwargs.setdefault("extra_body", {})
            for key, value in user_extra_body.items():
                if key in {"thinking", "functions", "function_call"}:
                    if key in {"functions", "function_call"}:
                        logger.warning("[Kimi] Dropping deprecated extra_body field %s; use tools/tool_choice", key)
                    continue
                extra_body[key] = clone_json_value(value)

        self._apply_reasoning_config(kwargs)
        self._apply_structured_output(kwargs)

        if not kwargs.get("extra_body"):
            kwargs.pop("extra_body", None)
        return kwargs

    async def ainvoke(self, messages: list[Message]) -> Message:
        kwargs = self._build_request_kwargs(messages, stream=False)

        try:
            response = await self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            logger.error("[Kimi] API call failed: %s", exc)
            raise

        choices = getattr(response, "choices", None)
        if not isinstance(choices, list) or not choices:
            logger.info("[Kimi] Non-stream response returned empty choices; treating as normal no-op.")
            return Message.assistant(content="")

        choice = choices[0]
        message_obj = getattr(choice, "message", None)
        if message_obj is None:
            logger.info("[Kimi] Non-stream response missing first choice message; treating as normal no-op.")
            return Message.assistant(content="")

        tool_calls = parse_openai_message_tool_calls(message_obj)
        if tool_calls:
            tool_calls = [self._mark_declared_provider_builtin_call(tool_call) for tool_call in tool_calls]
        reasoning = self._extract_reasoning_content(message_obj)
        finish_metadata = build_finish_reason_metadata(getattr(choice, "finish_reason", None))
        usage_metadata = self._normalize_usage(getattr(response, "usage", None))
        metadata = dict(finish_metadata or {})
        if usage_metadata is not None:
            metadata["usage"] = usage_metadata
        return Message.assistant(
            content=build_openai_compat_assistant_content(
                getattr(message_obj, "content", None),
                tool_calls,
                thinking=reasoning,
                provider="kimi",
            ),
            tool_calls=tool_calls,
            metadata=metadata or None,
        )

    async def astream(self, messages: list[Message]) -> AsyncGenerator:
        kwargs = self._build_request_kwargs(messages, stream=True)
        tools = kwargs.get("tools")

        tool_accumulator = ToolCallAccumulator(
            "Kimi",
            streaming_tools=resolve_streaming_tool_names(tools),
        )
        emitted_reasoning: set[str] = set()
        accumulated_reasoning = ""
        finish_metadata_event: dict[str, Any] | None = None
        usage_metadata: dict[str, int] | None = None
        received_done = False

        try:
            # OpenAI's high-level AsyncStream stops on either [DONE] or EOF and
            # does not expose which one occurred. Kimi explicitly requires
            # data: [DONE] as the completion authority, so consume the raw SSE
            # response here instead of treating finish_reason or clean EOF as
            # successful transmission.
            async with self.client.chat.completions.with_streaming_response.create(**kwargs) as response:
                async for data in self._iter_sse_data(response):
                    if data.strip() == "[DONE]":
                        received_done = True
                        break

                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise RuntimeError("Kimi returned an invalid SSE JSON data block") from exc

                    error_payload = self._get_attr_or_item(chunk, "error")
                    if error_payload:
                        raise RuntimeError(f"Kimi streaming error: {error_payload}")

                    choices = self._get_attr_or_item(chunk, "choices")
                    if not isinstance(choices, list) or not choices:
                        continue

                    choice = choices[0]
                    chunk_usage = self._extract_stream_usage(chunk, choice)
                    if chunk_usage is not None:
                        usage_metadata = chunk_usage

                    finish_event = build_finish_reason_event(
                        self._get_attr_or_item(choice, "finish_reason")
                    )
                    if finish_event is not None:
                        finish_metadata_event = finish_event

                    delta = self._get_attr_or_item(choice, "delta")
                    if delta is None:
                        continue

                    reasoning = self._get_attr_or_item(delta, "reasoning_content")
                    if isinstance(reasoning, str) and reasoning:
                        accumulated_reasoning += reasoning
                        thinking_event = build_dedup_thinking_event(reasoning, emitted_reasoning)
                        if thinking_event:
                            # Kimi reasoning_content is an SSE delta, not a replayable
                            # snapshot. Preserve that provenance so downstream
                            # presentation never deduplicates legitimate repeated
                            # characters/words (for example "똑" + "똑").
                            yield {**thinking_event, "thinking_delta": True}

                    content = self._get_attr_or_item(delta, "content")
                    if content:
                        yield {"type": "content", "content": content}

                    delta_tool_calls = self._get_attr_or_item(delta, "tool_calls")
                    if delta_tool_calls:
                        for tool_call_delta in delta_tool_calls:
                            for event in tool_accumulator.process_delta(tool_call_delta):
                                if event.get("type") == "tool_call":
                                    self._mark_declared_provider_builtin_call(event)
                                yield event
        except Exception as exc:
            logger.error("[Kimi] Stream API call failed: %s", exc)
            raise

        if not received_done:
            raise RuntimeError(
                "Kimi SSE stream ended before data: [DONE]; the transmitted assistant message is incomplete"
            )

        for pending_call in tool_accumulator.get_pending_tool_calls():
            logger.info("[Kimi] Yielding pending tool call: %s", pending_call.get("name"))
            yield self._mark_declared_provider_builtin_call(pending_call)

        if accumulated_reasoning:
            self._last_reasoning_content = accumulated_reasoning

        if usage_metadata is not None:
            yield {"type": "usage_metadata", "usage": usage_metadata}

        # finish_reason is useful metadata, but Kimi's transport is considered
        # complete only after [DONE], which has now been observed.
        if finish_metadata_event is not None:
            yield finish_metadata_event

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        if self._is_web_search_builtin_declaration(tool):
            return {"type": "builtin_function", "function": {"name": "$web_search"}}

        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return {}
        return {
            "type": "function",
            "function": {
                "name": utcp_tool.get("name", ""),
                "description": utcp_tool.get("description", ""),
                "parameters": self._normalize_moonshot_tool_schema(
                    utcp_tool.get("inputs", {"type": "object", "properties": {}})
                ),
            },
        }

    def _convert_messages_for_api(self, messages: list[Message]) -> list[dict[str, Any]]:
        return self._build_messages(messages)
