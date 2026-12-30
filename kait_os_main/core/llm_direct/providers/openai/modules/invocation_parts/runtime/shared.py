"""Shared helpers for OpenAI invocation flows."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.llm_direct.message import Message
from kait_os_main.core.llm_direct.providers.openai.compatibility import OpenAICompatibility
from kait_os_main.core.llm_direct.providers.openai.persistent_reasoning import (
    request_uses_persistent_reasoning,
    resolve_previous_deadline_from_messages,
)

logger = logging.getLogger(__name__)

OPENAI_NATIVE_TOOL_ALIAS_MAP = {
    "web_search": "web_search",
    "web_search_2025_08_26": "web_search",
    "file_search": "file_search",
    "attachment_search": "file_search",
    "code_interpreter": "code_execution",
    "code_execution": "code_execution",
    "x_search": "x_search",
    "collections_search": "collections_search",
    "mcp": "mcp",
}


def resolve_openai_compatible_provider_name(provider: Any) -> str:
    if provider is None:
        return "openai"

    getter = getattr(provider, "get_provider_name", None)
    if callable(getter):
        try:
            value = getter()
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip().lower()

    provider_name = getattr(provider, "_provider_name_override", None)
    if isinstance(provider_name, str) and provider_name.strip():
        return provider_name.strip().lower()

    return "openai"


def map_openai_native_tool_name(function_name: str | None) -> str | None:
    if not function_name:
        return None
    return OPENAI_NATIVE_TOOL_ALIAS_MAP.get(function_name)


def _resolve_openai_native_tool_usage_observability(mapped_name: str) -> str:
    if mapped_name in {"web_search", "x_search", "collections_search"}:
        return "opaque"
    if mapped_name in {"file_search", "code_execution", "mcp"}:
        return "provider_usage"
    return "opaque"


def _resolve_openai_native_tool_attribution_provider(mapped_name: str, provider_name: str) -> str | None:
    if mapped_name == "x_search":
        return "x"
    if mapped_name == "web_search":
        return "unknown"
    return None


def build_openai_native_tool_event(
    *,
    event_type: str,
    function_name: str | None,
    data: Any | None = None,
    provider_name: str = "openai",
) -> dict[str, Any] | None:
    mapped_name = map_openai_native_tool_name(function_name)
    if not mapped_name:
        return None

    event: dict[str, Any] = {
        "type": event_type,
        "tool_name": mapped_name,
        "provider": provider_name,
        "native_tool_provider": provider_name,
        "provider_native_tool_name": function_name,
        "usage_observability": _resolve_openai_native_tool_usage_observability(mapped_name),
    }
    attribution_provider = _resolve_openai_native_tool_attribution_provider(mapped_name, provider_name)
    if attribution_provider:
        event["attribution_provider"] = attribution_provider
    if data is not None:
        event["data"] = data
    return event


def _normalize_previous_response_id(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    normalized = raw_value.strip()
    return normalized or None


def resolve_persistent_previous_deadline(messages: list[Message]) -> str | None:
    """Recover the persisted reasoning deadline from the ORIGINAL Message objects.

    The formatter drops ``metadata`` from the wire dicts, so the deadline must be
    read here, before formatting, or expiry-based renewal never fires on the real
    invocation path.
    """
    if not isinstance(messages, list) or not messages:
        return None
    return resolve_previous_deadline_from_messages(
        messages,
        get_metadata=lambda message: getattr(message, "metadata", None),
    )


def _request_control_metadata(messages: list[Message]) -> dict[str, Any]:
    # The detached ledger is provider-visible context, not a new request. Stop
    # at the first non-ledger row even when it carries no controls: an older
    # recovery must never disable tools/continuity/transport on a new turn.
    for message in reversed(messages):
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return {}
        if metadata.get("runtime_internal") is True and metadata.get("delegated_work_runtime_tail") is True:
            continue
        return metadata
    return {}


def _request_disables_previous_response_id(messages: list[Message]) -> bool:
    return _request_control_metadata(messages).get("disable_previous_response_id") is True


def _request_disables_tools(messages: list[Message]) -> bool:
    return _request_control_metadata(messages).get("disable_tools_for_request") is True


def _request_disables_codex_websocket(messages: list[Message]) -> bool:
    return _request_control_metadata(messages).get("disable_codex_websocket_for_request") is True


def _provider_supports_request_local_codex_transport_override(provider: Any) -> bool:
    capability = getattr(
        provider,
        "supports_request_local_codex_websocket_override",
        None,
    )
    if not callable(capability):
        return False
    try:
        return capability() is True
    except Exception:
        logger.debug("Codex request-local transport capability hook failed", exc_info=True)
        return False


def _chat_history_replay_policy(messages: list[Message]) -> tuple[bool, str | None]:
    """Ignore pre-projection IDs; a new assistant response may continue this turn."""
    from kait_os_main.core.context.message_timestamps import HISTORY_REPLAY_REQUIRED

    if not any(
        message.role == "system"
        and isinstance(message.metadata, dict)
        and message.metadata.get(HISTORY_REPLAY_REQUIRED) is True
        for message in messages
    ):
        return False, None
    # History Messages have history identity metadata; only an assistant after
    # the latest ordinary user message can carry a fresh provider response ID.
    for message in reversed(messages):
        metadata = message.metadata
        if message.role == "user":
            if isinstance(metadata, dict) and metadata.get("runtime_internal") is True and metadata.get("delegated_work_runtime_tail") is True:
                continue
            break
        if message.role != "assistant" or not isinstance(metadata, dict) or metadata.get("history_message_id"):
            continue
        response_id = _normalize_previous_response_id(metadata.get("openai_response_id"))
        if response_id:
            return False, response_id
    return True, None


def _request_previous_response_policy(messages: list[Message]) -> tuple[bool, str | None]:
    if _request_disables_previous_response_id(messages):
        return True, None
    requires_replay, fresh_response_id = _chat_history_replay_policy(messages)
    if requires_replay or fresh_response_id:
        return requires_replay, fresh_response_id
    return False, _resolve_previous_response_id_from_message_metadata(messages)


def _resolve_previous_response_id_from_message_metadata(
    messages: list[Message],
) -> str | None:
    if _request_disables_previous_response_id(messages):
        return None

    # Recursion appends each provider assistant response before its KAIT tool
    # results. A current ``openai_response_id`` is stronger provenance than any
    # persisted-history alias, even if a later tool/user row copied stale request
    # metadata. Only fall back to previous-id aliases when no current response id
    # exists anywhere in the request history.
    for message in reversed(messages or []):
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        response_id = _normalize_previous_response_id(metadata.get("openai_response_id"))
        if response_id:
            return response_id

    for message in reversed(messages or []):
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        for key in ("openai_previous_response_id", "previous_response_id"):
            previous_response_id = _normalize_previous_response_id(metadata.get(key))
            if previous_response_id:
                return previous_response_id
    return None


def _bind_persistent_context(
    provider: Any, messages: list[Message], kwargs: dict[str, Any], *, use_responses_api: bool,
) -> None:
    if not request_uses_persistent_reasoning(kwargs):
        return
    if not use_responses_api:
        raise ValueError("Persistent reasoning requires the Responses API, not Chat Completions.")
    resolve = getattr(provider, "persistent_turn_context", None)
    if callable(resolve):
        kwargs.update(resolve(messages))
    elif deadline := resolve_persistent_previous_deadline(messages):
        kwargs["_persistent_previous_deadline"] = deadline


def prepare_openai_request_kwargs(
    provider: Any,
    messages: list[Message],
    *,
    stream_default: bool,
    log_prefix: str,
    log_multimodal_messages: bool = False,
) -> dict[str, Any]:
    disable_tools_for_request = _request_disables_tools(messages)
    if disable_tools_for_request:
        tools, tool_choice, native_tools, utcp_tools = None, None, [], []
        logger.info("%s Request-local tool suppression enabled", log_prefix)
    else:
        tools, tool_choice, native_tools, utcp_tools = _build_tools(provider)
    use_responses_api = provider._should_use_responses_api(messages)
    formatted_messages = provider._build_messages(
        messages,
        preserve_tool_content=use_responses_api,
    )

    if tools and log_multimodal_messages:
        logger.debug(
            "Streaming with %s tools (native: %s, utcp: %s)",
            len(tools),
            len(native_tools),
            len(utcp_tools),
        )

    if log_multimodal_messages:
        _log_multimodal_image_messages(formatted_messages)

    kwargs: dict[str, Any] = {
        "model": provider.model,
        "messages": formatted_messages,
        "stream": provider.config.get("stream", stream_default),
        "config": provider.config,
    }
    if use_responses_api:
        if "temperature" in provider.config:
            kwargs["temperature"] = provider.config.get("temperature")
    else:
        kwargs["temperature"] = provider.config.get("temperature", 0.7)
    _apply_structured_output(provider, kwargs, log_prefix, use_responses_api=use_responses_api)

    kwargs = OpenAICompatibility.prepare_api_params(provider.model, kwargs)
    _bind_persistent_context(provider, messages, kwargs, use_responses_api=use_responses_api)
    service_tier_resolver = getattr(provider, "_resolve_service_tier", None)
    if callable(service_tier_resolver):
        service_tier = service_tier_resolver()
        if service_tier is not None and "service_tier" not in kwargs:
            kwargs["service_tier"] = service_tier
    _apply_max_tokens(provider, kwargs, log_prefix)

    allow_tools_in_request = _allow_tools_in_request(
        provider,
        tools=tools,
        log_prefix=log_prefix,
    )

    if tools:
        if not allow_tools_in_request:
            tools = None
            tool_choice = None
        elif not use_responses_api:
            provider._validate_tools_for_chat_completions(tools)
        if tools:
            kwargs["tools"] = tools

    if tool_choice:
        if allow_tools_in_request and tools:
            kwargs["tool_choice"] = tool_choice
            logger.debug("%s tool_choice: %s", log_prefix, tool_choice)
        elif not allow_tools_in_request:
            logger.info("%s Structured Output mode disabled tool_choice for this request", log_prefix)

    disable_previous_response_id, previous_response_id = _request_previous_response_policy(messages)
    if previous_response_id and "previous_response_id" not in kwargs:
        kwargs["previous_response_id"] = previous_response_id
    if use_responses_api and disable_previous_response_id:
        kwargs["disable_previous_response_id"] = True
    if (
        use_responses_api
        and _request_disables_codex_websocket(messages)
        and _provider_supports_request_local_codex_transport_override(provider)
    ):
        kwargs["disable_codex_websocket_for_request"] = True

    if use_responses_api and (disable_tools_for_request or not allow_tools_in_request):
        # Consumed before request assembly; auto-admitted tools must obey the
        # same per-turn suppression as explicitly bound tools.
        kwargs["_suppress_media_tools"] = True

    if not use_responses_api and OpenAICompatibility.is_gpt6_model(provider.model):
        reasoning = kwargs.pop("reasoning", {})
        if isinstance(reasoning, dict) and reasoning.get("effort"):
            kwargs["reasoning_effort"] = reasoning["effort"]
        text = kwargs.pop("text", {})
        if isinstance(text, dict) and text.get("verbosity"):
            kwargs["verbosity"] = text["verbosity"]
        if "max_output_tokens" in kwargs:
            kwargs["max_completion_tokens"] = kwargs.pop("max_output_tokens")

    return kwargs


def prepare_openai_input_token_count_kwargs(
    provider: Any,
    messages: list[Message],
    *,
    log_prefix: str,
    request_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    disable_tools_for_request = _request_disables_tools(messages)
    if disable_tools_for_request:
        tools, tool_choice, native_tools, utcp_tools = None, None, [], []
        logger.info("%s Request-local tool suppression enabled", log_prefix)
    else:
        tools, tool_choice, native_tools, utcp_tools = _build_tools(provider)
    use_responses_api = provider._should_use_responses_api(messages)
    formatted_messages = provider._build_messages(
        messages,
        preserve_tool_content=use_responses_api,
    )

    if tools:
        logger.debug(
            "%s counting with %s tools (native: %s, utcp: %s)",
            log_prefix,
            len(tools),
            len(native_tools),
            len(utcp_tools),
        )

    kwargs: dict[str, Any] = {
        "model": provider.model,
        "messages": formatted_messages,
        "config": provider.config,
    }
    _apply_structured_output(provider, kwargs, log_prefix, use_responses_api=use_responses_api)

    kwargs = OpenAICompatibility.prepare_api_params(provider.model, kwargs)

    allow_tools_in_request = _allow_tools_in_request(
        provider,
        tools=tools,
        log_prefix=log_prefix,
    )

    if tools and allow_tools_in_request and not use_responses_api:
        provider._validate_tools_for_chat_completions(tools)

    if tools and allow_tools_in_request:
        kwargs["tools"] = tools

    if tool_choice and allow_tools_in_request and tools:
        kwargs["tool_choice"] = tool_choice
        logger.debug("%s token-count tool_choice: %s", log_prefix, tool_choice)

    disable_previous_response_id, previous_response_id = _request_previous_response_policy(messages)
    if previous_response_id and "previous_response_id" not in kwargs:
        kwargs["previous_response_id"] = previous_response_id
    if request_overrides:
        kwargs.update(request_overrides)
    if use_responses_api and disable_previous_response_id:
        kwargs["disable_previous_response_id"] = True

    _bind_persistent_context(provider, messages, kwargs, use_responses_api=use_responses_api)
    if use_responses_api and (disable_tools_for_request or not allow_tools_in_request):
        kwargs["_suppress_media_tools"] = True
    return provider._prepare_input_token_count_kwargs(kwargs)


def _build_tools(provider: Any) -> tuple[list[dict[str, Any]] | None, Any, list[dict[str, Any]], list[dict[str, Any]]]:
    native_tools = provider._build_native_tools_from_config()

    utcp_tools: list[dict[str, Any]] = []
    raw_tools = provider.config.get("tools")
    if raw_tools:
        for tool in raw_tools:
            converted_tool = provider._convert_utcp_to_native(tool)
            if isinstance(converted_tool, list):
                utcp_tools.extend(
                    item for item in converted_tool if isinstance(item, dict)
                )
            elif isinstance(converted_tool, dict):
                utcp_tools.append(converted_tool)

    all_tools = native_tools + utcp_tools
    tools = provider._filter_invalid_native_tools(all_tools) if all_tools else None

    tool_choice = None
    if provider.config.get("tool_choice"):
        tool_choice = provider._build_tool_choice(provider.config["tool_choice"], tools)

    return tools, tool_choice, native_tools, utcp_tools


def _allow_tools_in_request(
    provider: Any,
    *,
    tools: list[dict[str, Any]] | None,
    log_prefix: str,
) -> bool:
    # Check provider policy even for an empty static list: a video reference
    # may admit a native tool later in the Responses preparation pass.
    if not (provider.response_schema and provider.supports_structured_output()):
        return True

    checker = getattr(provider, "_supports_structured_output_with_tools", None)
    if not callable(checker):
        return True

    try:
        allow_tools = checker(provider.model)
    except TypeError:
        allow_tools = checker()

    if allow_tools is False:
        logger.info(
            "%s Structured Output mode skipped tools for model '%s' (provider contract disallows tools + schema)",
            log_prefix,
            provider.model,
        )
        return False

    return True


def _build_structured_output_format(provider: Any) -> dict[str, Any]:
    schema = provider.response_schema
    schema_preparer = getattr(provider, "_prepare_structured_output_schema", None)
    if callable(schema_preparer):
        prepared_schema = schema_preparer(schema)
        if isinstance(prepared_schema, dict):
            schema = prepared_schema

    return {
        "type": "json_schema",
        "name": "kait_response",
        "strict": False,
        "schema": schema,
    }


def _apply_structured_output(
    provider: Any,
    kwargs: dict[str, Any],
    log_prefix: str,
    *,
    use_responses_api: bool,
) -> None:
    if not (provider.response_schema and provider.supports_structured_output()):
        return

    structured_format = _build_structured_output_format(provider)
    if use_responses_api:
        text_config = kwargs.get("text")
        if not isinstance(text_config, dict):
            text_config = {}
        text_config["format"] = structured_format
        kwargs["text"] = text_config
        kwargs.pop("response_format", None)
        logger.info("%s Structured Output enabled via Responses text.format", log_prefix)
        return

    kwargs["response_format"] = {
        "type": "json_schema",
        "json_schema": structured_format,
    }
    logger.info("%s Structured Output enabled via Chat Completions response_format", log_prefix)


def _apply_max_tokens(provider: Any, kwargs: dict[str, Any], log_prefix: str) -> None:
    if "max_tokens" in kwargs or "max_completion_tokens" in kwargs or "max_output_tokens" in kwargs:
        return

    max_tokens_value = provider._resolve_max_tokens()
    if max_tokens_value is None:
        return

    capabilities = OpenAICompatibility.get_model_capabilities(provider.model)
    param_name = capabilities.get("param_name", "max_tokens")
    kwargs[param_name] = max_tokens_value
    logger.debug(
        "%s Applying max token limit %s via param %s",
        log_prefix,
        max_tokens_value,
        param_name,
    )


def _log_multimodal_image_messages(formatted_messages: list[dict[str, Any]]) -> None:
    for index, msg in enumerate(formatted_messages):
        content = msg.get("content")
        if not isinstance(content, list):
            continue

        image_parts = [
            part
            for part in content
            if isinstance(part, dict) and part.get("type") == "image_url"
        ]
        if not image_parts:
            continue

        logger.info("[OpenAI Stream] Message %s has %s images in multimodal format", index, len(image_parts))
        first_url = image_parts[0].get("image_url", {}).get("url", "")
        if first_url.startswith("data:"):
            logger.info("[OpenAI Stream] Image is base64 data URL (length: %s)", len(first_url))
        else:
            logger.info("[OpenAI Stream] Image URL: %s...", first_url[:100])
