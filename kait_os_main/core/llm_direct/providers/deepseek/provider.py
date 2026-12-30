"""DeepSeek V4 Direct provider.

DeepSeek owns Chat Completions normalization locally.  The shared OpenAI
Responses parser/stream machinery is reused only for the explicitly selected,
stateless Flash/Pro Responses surface.

Official references:
- https://api-docs.deepseek.com/quick_start/pricing
- https://api-docs.deepseek.com/api/create-chat-completion
- https://api-docs.deepseek.com/guides/thinking_mode
- https://api-docs.deepseek.com/guides/tool_calls
- https://api-docs.deepseek.com/guides/json_mode
- https://api-docs.deepseek.com/guides/prefix_caching
- https://api-docs.deepseek.com/api/create-completion
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncGenerator, Mapping
from typing import Any

from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from kait_os_main.utils.json_utils import clone_json_value

from ...base import BaseLLMProvider
from ...message import Message
from ...token_policies import resolve_adaptive_output_budget, resolve_manifest_model_max_output
from ...utils import (
    APIKeyManager,
    ClientPool,
    ToolCallAccumulator,
    make_pool_key,
    resolve_streaming_tool_names,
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
from ..openai.modules import (
    OpenAIProviderConfigMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
)
from ..openai.modules.invocation_parts import (
    run_non_stream_invoke,
    stream_responses_api,
)
from ..openai.modules.invocation_parts.runtime.provider_concurrency import (
    provider_concurrency_gate,
)
from ..openai.modules.invocation_parts.runtime.shared import _apply_structured_output

logger = logging.getLogger(__name__)

_client_pool: ClientPool[AsyncOpenAI] = ClientPool("deepseek")

DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_BETA_BASE_URL = "https://api.deepseek.com/beta"
DEEPSEEK_FLASH_MODEL = "deepseek-v4-flash"
DEEPSEEK_PRO_MODEL = "deepseek-v4-pro"
DEEPSEEK_V4_MODELS = frozenset({DEEPSEEK_FLASH_MODEL, DEEPSEEK_PRO_MODEL})
DEEPSEEK_REASONING_EFFORTS = frozenset({"low", "high", "max"})
DEEPSEEK_FIM_DEFAULT_MAX_TOKENS = 128


class DeepSeekProvider(
    OpenAIProviderConfigMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
    BaseLLMProvider,
):
    """Official DeepSeek V4 Chat/Responses/FIM provider contract."""

    def __init__(self, model: str, api_key: str | None = None, config: dict[str, Any] | None = None):
        super().__init__(model, api_key, config)
        self._validate_model()

        resolved_api_key = APIKeyManager.get_api_key_sync("deepseek", api_key)
        if not resolved_api_key:
            resolved_api_key = os.getenv("DEEPSEEK_API_KEY")
        if not resolved_api_key:
            raise ValueError("DeepSeek API key is required (DEEPSEEK_API_KEY)")
        self.api_key = resolved_api_key

        base_url = self._resolve_deepseek_base_url()
        pool_key = make_pool_key(resolved_api_key, base_url)

        def create_client() -> AsyncOpenAI:
            return AsyncOpenAI(
                api_key=resolved_api_key,
                base_url=base_url,
                http_client=DefaultAsyncHttpxClient(verify=shared_verify_context()),
            )

        self.client = _client_pool.get_or_create(pool_key, create_client)
        self.formatter = self._init_formatter(
            "openai",
            provider_config=self.config,
            base_url=base_url,
        )
        self._last_reasoning_content: str | None = None

        logger.info(
            "[DeepSeek] Initialized model=%s transport=%s beta=%s thinking=%s",
            self.model,
            "responses" if self._should_use_responses_api() else "chat",
            self._is_beta_enabled(),
            self._is_thinking_mode(),
        )

    @staticmethod
    def _coerce_bool(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "on", "enabled"}:
                return True
            if normalized in {"false", "0", "no", "off", "disabled", ""}:
                return False
        return None

    def _config_scopes(self) -> tuple[dict[str, Any], ...]:
        if not isinstance(self.config, dict):
            return ({},)
        nested = self.config.get("config")
        nested = nested if isinstance(nested, dict) else {}
        return (self.config, nested)

    def _config_value(self, *keys: str, default: Any = None) -> Any:
        for scope in self._config_scopes():
            for key in keys:
                if key in scope:
                    return scope.get(key)
        return default

    def _validate_model(self) -> None:
        if self.model not in DEEPSEEK_V4_MODELS:
            raise ValueError(
                f"DeepSeek Direct supports only deepseek-v4-flash and deepseek-v4-pro; received {self.model!r}."
            )

    def _is_beta_enabled(self) -> bool:
        raw_beta = self._config_value("deepseek_beta", default=False)
        if isinstance(raw_beta, dict):
            raw_beta = raw_beta.get("enabled", True)
        return self._coerce_bool(raw_beta) is True

    def _resolve_deepseek_base_url(self) -> str:
        explicit = self._extract_base_url()
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip().rstrip("/")
        return DEEPSEEK_BETA_BASE_URL if self._is_beta_enabled() else DEEPSEEK_BASE_URL

    def _resolve_responses_api_mode(self) -> str:
        raw_mode = self._config_value("deepseek_transport", "responses_mode", default="chat")
        if isinstance(raw_mode, str):
            normalized = raw_mode.strip().lower()
            if normalized in {"responses", "chat"}:
                return normalized
        return "chat"

    def _should_use_responses_api(self, messages: list[Any] | None = None) -> bool:
        del messages
        if self._resolve_responses_api_mode() != "responses":
            return False
        self._validate_model()
        return True

    def _responses_config(self) -> dict[str, Any]:
        raw_responses = self._config_value("responses", default={})
        return raw_responses if isinstance(raw_responses, dict) else {}

    def _apply_responses_request_defaults(self, responses_kwargs: dict[str, Any]) -> None:
        """DeepSeek Responses is stateless; do not inherit OpenAI server-state defaults."""
        responses_kwargs.pop("store", None)
        responses_kwargs.pop("conversation", None)
        responses_kwargs.pop("context_management", None)
        responses_kwargs.pop("compact_threshold", None)
        responses_kwargs.pop("include", None)
        responses_kwargs.pop("background", None)
        responses_kwargs.pop("service_tier", None)
        responses_kwargs.pop("max_tool_calls", None)
        responses_kwargs.pop("previous_response_id", None)

    def _prepare_responses_kwargs(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> dict[str, Any]:
        del allow_previous_response_id
        self._validate_model()

        request_plan = self._build_responses_request_plan(
            kwargs,
            allow_previous_response_id=False,
        )
        responses_kwargs = request_plan.request_kwargs

        for unsupported in (
            "previous_response_id",
            "store",
            "conversation",
            "context_management",
            "compact_threshold",
            "include",
            "background",
            "service_tier",
            "max_tool_calls",
            "metadata",
            "prompt_cache_key",
            "prompt_cache_retention",
            "safety_identifier",
            "truncation",
            "user",
        ):
            responses_kwargs.pop(unsupported, None)

        responses_kwargs.pop("config", None)
        responses_kwargs.pop("stream", None)
        responses_kwargs.pop("temperature", None)
        responses_kwargs.pop("top_p", None)
        responses_kwargs.pop("frequency_penalty", None)
        responses_kwargs.pop("presence_penalty", None)

        if "max_output_tokens" not in responses_kwargs:
            if "max_completion_tokens" in responses_kwargs:
                responses_kwargs["max_output_tokens"] = responses_kwargs.pop("max_completion_tokens")
            elif "max_tokens" in responses_kwargs:
                responses_kwargs["max_output_tokens"] = responses_kwargs.pop("max_tokens")

        effort = self._resolve_reasoning_effort()
        if effort is not None:
            reasoning = responses_kwargs.get("reasoning")
            reasoning = dict(reasoning) if isinstance(reasoning, dict) else {}
            reasoning["effort"] = effort
            responses_kwargs["reasoning"] = reasoning

        # Both invocation paths converge here; the streaming caller does not run
        # the shared non-stream request preparer that normally adds text.format.
        _apply_structured_output(self, responses_kwargs, "[DeepSeek]", use_responses_api=True)
        self._normalize_responses_tooling_request_kwargs(responses_kwargs)
        return responses_kwargs

    def _is_thinking_mode(self) -> bool:
        thinking = self._config_value("thinking", default=None)
        if isinstance(thinking, dict):
            thinking_type = thinking.get("type")
            if isinstance(thinking_type, str):
                return thinking_type.strip().lower() != "disabled"
        explicit = self._coerce_bool(thinking)
        if explicit is not None:
            return explicit
        return True

    def _build_thinking_param(self) -> dict[str, str]:
        return {"type": "enabled" if self._is_thinking_mode() else "disabled"}

    def _resolve_reasoning_effort(self) -> str | None:
        if not self._is_thinking_mode():
            return None
        raw_effort = self._config_value("reasoning_effort", default=None)
        if raw_effort is None:
            thinking = self._config_value("thinking", default=None)
            if isinstance(thinking, dict):
                raw_effort = thinking.get("effort") or thinking.get("reasoning_effort")
        if raw_effort is None:
            return None
        normalized = str(raw_effort).strip().lower()
        if normalized not in DEEPSEEK_REASONING_EFFORTS:
            raise ValueError("DeepSeek reasoning_effort must be 'low', 'high' or 'max'.")
        return normalized

    def _resolve_max_tokens(self) -> int:
        try:
            manifest = self.manifest
        except AttributeError:
            manifest = None
        model_max = resolve_manifest_model_max_output(manifest, self.model)
        return resolve_adaptive_output_budget(
            explicit_values=(
                self._config_value("max_tokens", default=None),
                self._config_value("output_token_limit", default=None),
                self._config_value("max_output_tokens", default=None),
                os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS"),
            ),
            model_max_output=model_max,
        )

    @staticmethod
    def _message_has_tool_calls(message: Message, formatted: Mapping[str, Any] | None = None) -> bool:
        if isinstance(getattr(message, "tool_calls", None), list) and message.tool_calls:
            return True
        content = getattr(message, "content", None)
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "tool_use" for part in content
        ):
            return True
        return bool(isinstance(formatted, Mapping) and formatted.get("tool_calls"))

    @classmethod
    def _active_tool_subturn_assistant_index(cls, messages: list[Message]) -> int | None:
        last_user_index = -1
        for index, message in enumerate(messages):
            if str(getattr(message, "role", "")).strip().lower() == "user":
                last_user_index = index

        for index in range(len(messages) - 1, last_user_index, -1):
            message = messages[index]
            if str(getattr(message, "role", "")).strip().lower() != "assistant":
                continue
            if cls._message_has_tool_calls(message):
                return index
        return None

    @staticmethod
    def _extract_assistant_prefix(message: Message) -> str | None:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        raw_prefix = metadata.get("deepseek_prefix")
        if not isinstance(raw_prefix, str):
            return None
        normalized = raw_prefix.strip()
        return normalized or None

    def _apply_assistant_prefix(
        self,
        messages: list[Message],
        formatted_messages: list[dict[str, Any]],
    ) -> None:
        if not messages or not formatted_messages:
            return
        last_message = messages[-1]
        if str(getattr(last_message, "role", "")).strip().lower() != "assistant":
            return
        prefix = self._extract_assistant_prefix(last_message)
        if not prefix:
            return
        if not self._is_beta_enabled():
            raise ValueError("DeepSeek assistant prefix requires deepseek_beta=true.")
        formatted_messages[-1]["content"] = prefix
        formatted_messages[-1]["prefix"] = True

    def _build_messages(
        self,
        messages: list[Message],
        *,
        preserve_tool_content: bool = False,
    ) -> list[dict[str, Any]]:
        formatter = getattr(self, "formatter", None)
        if formatter is None:
            from ...formatters.openai.formatter import OpenAIMessageFormatter

            formatter = OpenAIMessageFormatter(
                provider_config=getattr(self, "config", {}) or {},
                base_url=None,
            )
            self.formatter = formatter

        if preserve_tool_content:
            try:
                formatted = formatter.format_messages(
                    messages,
                    preserve_tool_content=True,
                )
            except TypeError:
                formatted = formatter.format_messages(messages)
        else:
            formatted = formatter.format_messages(messages)

        active_tool_assistant_index = self._active_tool_subturn_assistant_index(messages)
        if active_tool_assistant_index is not None and active_tool_assistant_index < len(formatted):
            reasoning = extract_reasoning_content_from_message(messages[active_tool_assistant_index])
            if reasoning:
                formatted[active_tool_assistant_index]["reasoning_content"] = reasoning
                logger.debug(
                    "[DeepSeek] Replaying active tool-subturn reasoning_content (message=%s len=%s)",
                    active_tool_assistant_index,
                    len(reasoning),
                )

        self._apply_assistant_prefix(messages, formatted)
        for message in formatted:
            message.pop("metadata", None)
        return formatted

    def _prepare_structured_output_schema(self, schema: Any) -> dict[str, Any]:
        if not isinstance(schema, dict):
            return {"type": "object", "properties": {}}
        return clone_json_value(schema)

    def supports_structured_output(self) -> bool:
        return self._resolve_responses_api_mode() == "responses" and super().supports_structured_output()

    def _apply_json_output(self, kwargs: dict[str, Any]) -> None:
        # Chat JSON Object mode is not schema conformance. Never silently weaken
        # a requested schema, and never remove Responses text.format support.
        configured = self._config_value("response_format", default=None)
        if self.response_schema is not None or (
            isinstance(configured, dict) and configured.get("type") == "json_schema"
        ):
            raise ValueError(
                "DeepSeek Chat does not support JSON schema output; select Responses "
                "(deepseek_transport='responses') and set_response_schema() instead."
            )
        if configured is not None:
            if not isinstance(configured, dict) or configured.get("type") not in {"text", "json_object"}:
                raise ValueError("DeepSeek Chat response_format.type must be 'text' or 'json_object'.")
            kwargs["response_format"] = clone_json_value(configured)

    def _resolve_tools_strict_mode(self) -> tuple[bool, str]:
        raw_value = self._config_value("tools_strict_mode", "strict", default=False)
        enabled = self._coerce_bool(raw_value) is True
        if not enabled:
            return False, "default:false"
        if not self._is_beta_enabled():
            raise ValueError("DeepSeek strict tools require deepseek_beta=true.")
        return True, "config.tools_strict_mode=true+deepseek_beta"

    @classmethod
    def _apply_deepseek_strict_schema_constraints(cls, schema: Any) -> None:
        if not isinstance(schema, dict):
            return
        properties = schema.get("properties")
        if schema.get("type") == "object" or isinstance(properties, dict):
            if not isinstance(properties, dict):
                properties = {}
                schema["properties"] = properties
            schema["required"] = list(properties.keys())
            schema["additionalProperties"] = False
            for child in properties.values():
                cls._apply_deepseek_strict_schema_constraints(child)
        items = schema.get("items")
        if isinstance(items, dict):
            cls._apply_deepseek_strict_schema_constraints(items)
        for key in ("anyOf", "oneOf", "allOf"):
            variants = schema.get(key)
            if isinstance(variants, list):
                for variant in variants:
                    cls._apply_deepseek_strict_schema_constraints(variant)

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return {}
        parameters = clone_json_value(utcp_tool.get("inputs", {"type": "object", "properties": {}}))
        function_payload: dict[str, Any] = {
            "name": utcp_tool.get("name", ""),
            "description": utcp_tool.get("description", ""),
            "parameters": parameters,
        }
        strict_enabled, _ = self._resolve_tools_strict_mode()
        if strict_enabled:
            function_payload["strict"] = True
            self._apply_deepseek_strict_schema_constraints(parameters)
        return {"type": "function", "function": function_payload}

    def get_prompt_tools_payload(self, messages: list[Message], *, streaming: bool = True) -> Any:
        if self._should_use_responses_api(messages):
            # Current streaming Responses producer omits bound tools entirely.
            if streaming:
                return None
            from kait_os_main.core.llm_direct.providers.openai.modules.invocation import OpenAIProviderInvocationMixin

            return OpenAIProviderInvocationMixin.get_prompt_tools_payload(self, messages, streaming=False)
        return self._build_chat_tools()

    def _build_chat_tools(self) -> list[dict[str, Any]] | None:
        raw_tools = self._config_value("tools", default=None)
        if not isinstance(raw_tools, list):
            return None
        converted = [self._convert_utcp_to_native(tool) for tool in raw_tools]
        return [tool for tool in converted if tool]

    def _build_chat_request_kwargs(
        self,
        messages: list[Message],
        *,
        stream: bool,
    ) -> dict[str, Any]:
        thinking_enabled = self._is_thinking_mode()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": self._build_messages(messages),
            "stream": stream,
            "extra_body": {"thinking": self._build_thinking_param()},
        }

        reasoning_effort = self._resolve_reasoning_effort()
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort

        max_tokens = self._resolve_max_tokens()
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        if not thinking_enabled:
            for key, default in (
                ("temperature", None),
                ("top_p", None),
                ("frequency_penalty", None),
                ("presence_penalty", None),
            ):
                value = self._config_value(key, default=default)
                if value is not None:
                    kwargs[key] = value
        else:
            ignored = [
                key
                for key in ("temperature", "top_p", "frequency_penalty", "presence_penalty")
                if self._config_value(key, default=None) is not None
            ]
            if ignored:
                logger.info(
                    "[DeepSeek] Ignoring sampling fields while thinking is enabled: %s",
                    ", ".join(ignored),
                )

        tools = self._build_chat_tools()
        if tools:
            kwargs["tools"] = tools
            tool_choice = self._config_value("tool_choice", default=None)
            if tool_choice is not None:
                kwargs["tool_choice"] = self._build_tool_choice(tool_choice, tools)
            if self._coerce_bool(self._config_value("disable_parallel_tool_use", default=False)) is True:
                kwargs["parallel_tool_calls"] = False

        self._apply_json_output(kwargs)
        return kwargs

    @staticmethod
    def _coerce_usage_int(value: Any) -> int:
        if value is None or isinstance(value, bool):
            return 0
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def _extract_chat_usage(self, usage: Any) -> dict[str, int]:
        if not usage:
            return {}
        prompt_tokens = self._coerce_usage_int(self._get_attr_or_item(usage, "prompt_tokens", 0))
        completion_tokens = self._coerce_usage_int(self._get_attr_or_item(usage, "completion_tokens", 0))
        total_tokens = self._coerce_usage_int(self._get_attr_or_item(usage, "total_tokens", 0))
        if not total_tokens:
            total_tokens = prompt_tokens + completion_tokens

        prompt_details = self._get_attr_or_item(usage, "prompt_tokens_details")
        completion_details = self._get_attr_or_item(usage, "completion_tokens_details")
        cache_hit_tokens = self._coerce_usage_int(
            self._get_attr_or_item(prompt_details, "cached_tokens", 0)
            or self._get_attr_or_item(usage, "prompt_cache_hit_tokens", 0)
        )
        cache_miss_tokens = self._coerce_usage_int(self._get_attr_or_item(usage, "prompt_cache_miss_tokens", 0))
        reasoning_tokens = self._coerce_usage_int(
            self._get_attr_or_item(completion_details, "reasoning_tokens", 0)
            or self._get_attr_or_item(usage, "reasoning_tokens", 0)
        )
        if cache_miss_tokens == 0 and prompt_tokens >= cache_hit_tokens:
            cache_miss_tokens = prompt_tokens - cache_hit_tokens

        normalized = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cache_hit_tokens,
            "cache_hit_tokens": cache_hit_tokens,
            "cache_miss_tokens": cache_miss_tokens,
        }
        if reasoning_tokens:
            normalized["reasoning_tokens"] = reasoning_tokens
        return normalized

    def _normalize_response_usage(self, usage: Any) -> dict[str, int]:
        normalized = super()._normalize_response_usage(usage)
        if not normalized:
            return normalized
        input_tokens = normalized.get("input_tokens", 0)
        cached_tokens = normalized.get("cached_tokens", 0)
        normalized["cache_hit_tokens"] = cached_tokens
        normalized["cache_miss_tokens"] = max(0, input_tokens - cached_tokens)
        return normalized

    def _build_chat_message(self, response: Any) -> Message:
        usage_dict = self._extract_chat_usage(getattr(response, "usage", None))
        choices = getattr(response, "choices", None)
        if not isinstance(choices, list) or not choices:
            metadata = {"usage": usage_dict} if usage_dict else None
            return Message.assistant(content="", metadata=metadata)

        choice = choices[0]
        message_obj = getattr(choice, "message", None)
        if message_obj is None:
            metadata = {"usage": usage_dict} if usage_dict else None
            return Message.assistant(content="", metadata=metadata)

        tool_calls = parse_openai_message_tool_calls(message_obj)
        reasoning = getattr(message_obj, "reasoning_content", None)
        if isinstance(reasoning, str) and reasoning:
            self._last_reasoning_content = reasoning

        metadata = build_finish_reason_metadata(getattr(choice, "finish_reason", None)) or {}
        if usage_dict:
            metadata["usage"] = usage_dict
        system_fingerprint = getattr(response, "system_fingerprint", None)
        if isinstance(system_fingerprint, str) and system_fingerprint.strip():
            metadata["system_fingerprint"] = system_fingerprint.strip()

        return Message.assistant(
            content=build_openai_compat_assistant_content(
                getattr(message_obj, "content", None),
                tool_calls,
                thinking=reasoning,
                provider="deepseek",
            ),
            tool_calls=tool_calls,
            metadata=metadata or None,
        )

    async def ainvoke(self, messages: list[Message]) -> Message:
        if self._should_use_responses_api(messages):
            async with provider_concurrency_gate(self, "invoke") as lease:
                message = await run_non_stream_invoke(self, messages)
            if lease is not None:
                metadata = dict(getattr(message, "metadata", None) or {})
                metadata["provider_concurrency"] = lease.to_metadata()
                message.metadata = metadata
            return message

        kwargs = self._build_chat_request_kwargs(messages, stream=False)
        try:
            response = await self.client.chat.completions.create(**kwargs)
        except Exception:
            logger.exception("[DeepSeek] Chat invocation failed")
            raise
        return self._build_chat_message(response)

    async def astream(self, messages: list[Message]) -> AsyncGenerator[dict[str, Any], None]:
        if self._should_use_responses_api(messages):
            stream_kwargs = {
                "model": self.model,
                "messages": self._build_messages(messages, preserve_tool_content=True),
                "stream": True,
                "config": self.config,
            }
            max_tokens = self._resolve_max_tokens()
            if max_tokens:
                stream_kwargs["max_output_tokens"] = max_tokens
            async with provider_concurrency_gate(self, "stream") as lease:
                if lease is not None:
                    yield {"type": "response_metadata", "provider_concurrency": lease.to_metadata()}
                async for event in stream_responses_api(
                    self,
                    stream_kwargs,
                    provider_concurrency=lease.to_metadata() if lease is not None else None,
                ):
                    yield event
            return

        kwargs = self._build_chat_request_kwargs(messages, stream=True)
        try:
            stream = await self.client.chat.completions.create(**kwargs)
        except Exception:
            logger.exception("[DeepSeek] Chat stream failed")
            raise

        tools = kwargs.get("tools")
        tool_accumulator = ToolCallAccumulator(
            "DeepSeek",
            streaming_tools=resolve_streaming_tool_names(tools),
        )
        emitted_reasoning: set[str] = set()
        accumulated_reasoning: list[str] = []
        finish_metadata_event: dict[str, Any] | None = None
        latest_usage: dict[str, int] | None = None

        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage:
                latest_usage = self._extract_chat_usage(usage)
            choices = getattr(chunk, "choices", None)
            if not choices:
                continue

            choice = choices[0]
            finish_event = build_finish_reason_event(getattr(choice, "finish_reason", None))
            if finish_event is not None:
                finish_metadata_event = finish_event

            delta = getattr(choice, "delta", None)
            if not delta:
                continue

            reasoning_chunk = getattr(delta, "reasoning_content", None)
            if reasoning_chunk:
                accumulated_reasoning.append(reasoning_chunk)
                thinking_event = build_dedup_thinking_event(reasoning_chunk, emitted_reasoning)
                if thinking_event:
                    yield thinking_event

            content_chunk = getattr(delta, "content", None)
            if content_chunk:
                yield {"type": "content", "content": content_chunk}

            tool_call_deltas = getattr(delta, "tool_calls", None)
            if tool_call_deltas:
                for tool_call_delta in tool_call_deltas:
                    for event in tool_accumulator.process_delta(tool_call_delta):
                        yield event

        for pending_call in tool_accumulator.get_pending_tool_calls():
            yield pending_call

        if accumulated_reasoning:
            self._last_reasoning_content = "".join(accumulated_reasoning)

        if latest_usage:
            yield {"type": "usage_metadata", "usage": latest_usage}
        if finish_metadata_event is not None:
            yield finish_metadata_event

    async def afim_complete(
        self,
        prompt: str,
        *,
        suffix: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        stop: str | list[str] | None = None,
    ) -> dict[str, Any]:
        """Run DeepSeek beta FIM completion on ``deepseek-v4-pro`` only."""
        if self.model != DEEPSEEK_PRO_MODEL:
            raise ValueError("DeepSeek FIM is supported only by deepseek-v4-pro.")
        if not self._is_beta_enabled():
            raise ValueError("DeepSeek FIM requires deepseek_beta=true.")
        if not isinstance(prompt, str) or not prompt:
            raise ValueError("DeepSeek FIM prompt must be a non-empty string.")

        if max_tokens is not None and (
            isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 4096
        ):
            raise ValueError("DeepSeek FIM max_tokens must be an integer in 1..4096.")

        request: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "max_tokens": DEEPSEEK_FIM_DEFAULT_MAX_TOKENS if max_tokens is None else max_tokens,
        }
        if suffix is not None:
            request["suffix"] = suffix
        if temperature is not None:
            request["temperature"] = temperature
        if top_p is not None:
            request["top_p"] = top_p
        if stop is not None:
            request["stop"] = stop

        response = await self.client.completions.create(**request)
        choices = getattr(response, "choices", None)
        first_choice = choices[0] if isinstance(choices, list) and choices else None
        usage = self._extract_chat_usage(getattr(response, "usage", None))
        return {
            "text": getattr(first_choice, "text", "") if first_choice is not None else "",
            "finish_reason": (getattr(first_choice, "finish_reason", None) if first_choice is not None else None),
            "usage": usage or None,
        }

    def get_last_reasoning_content(self) -> str | None:
        return self._last_reasoning_content

    def clear_reasoning_content(self) -> None:
        self._last_reasoning_content = None

    def _convert_messages_for_api(self, messages: list[Message]) -> list[dict[str, Any]]:
        return self._build_messages(messages)
