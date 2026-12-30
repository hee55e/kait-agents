"""Chat Completions streaming flow for OpenAI invocation."""

from __future__ import annotations

import logging
from kait_os_main.core.llm_direct.base import stream_lifetime
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.token_usage import build_provider_tool_context_trace_from_request
from kait_os_main.core.llm_direct.utils import ToolCallAccumulator, resolve_streaming_tool_names

from ..runtime import resolve_openai_compatible_provider_name

logger = logging.getLogger(__name__)


async def stream_chat_completions(
    provider: Any,
    stream_kwargs: dict[str, Any],
) -> AsyncGenerator[dict[str, Any], None]:
    stream_kwargs["stream"] = True
    if provider.config.get("disable_parallel_tool_use"):
        stream_kwargs["parallel_tool_calls"] = False
        logger.debug("[OpenAI] Disabled parallel_tool_calls for Chat Completions (Stream)")

    tool_context_trace = _build_openai_chat_stream_tool_context_trace(provider, stream_kwargs)
    response = await _create_chat_stream_with_retry(provider, stream_kwargs)
    async with stream_lifetime(response):
        if _tool_context_trace_has_applied_payload(tool_context_trace):
            yield {"type": "response_metadata", "tool_context_trace": tool_context_trace}

        tool_accumulator = ToolCallAccumulator(
            "OpenAI",
            streaming_tools=resolve_streaming_tool_names(stream_kwargs.get("tools")),
        )
        emitted_service_tier: str | None = None
        emitted_reasoning_snippets: set[str] = set()

        async for chunk in response:
            if not chunk.choices or not chunk.choices[0].delta:
                continue

            delta = chunk.choices[0].delta
            service_tier = getattr(chunk, "service_tier", None)
            if isinstance(service_tier, str) and service_tier.strip():
                normalized_service_tier = service_tier.strip()
                if normalized_service_tier != emitted_service_tier:
                    emitted_service_tier = normalized_service_tier
                    yield {"type": "response_metadata", "service_tier": normalized_service_tier}
            thinking_event = _build_thinking_event_from_delta(provider, chunk, delta, emitted_reasoning_snippets)
            if thinking_event:
                yield thinking_event

            if delta.content:
                yield {"type": "content", "content": delta.content}

            if hasattr(delta, "tool_calls") and delta.tool_calls:
                for tool_call_delta in delta.tool_calls:
                    for event in tool_accumulator.process_delta(tool_call_delta):
                        yield event

            finish_reason = getattr(chunk.choices[0], "finish_reason", None)
            if finish_reason:
                logger.debug("[OpenAI] Stream finish_reason: %s", finish_reason)

        pending_calls = tool_accumulator.get_pending_tool_calls()
        for pending_call in pending_calls:
            logger.info("[OpenAI] Yielding pending tool call: %s", pending_call.get("name"))
            yield pending_call


async def _create_chat_stream_with_retry(provider: Any, stream_kwargs: dict[str, Any]) -> Any:
    return await provider.client.chat.completions.create(**stream_kwargs)


def _tool_context_trace_has_applied_payload(trace: dict[str, Any] | None) -> bool:
    return isinstance(trace, dict) and bool(trace.get("applied"))


def _build_openai_chat_stream_tool_context_trace(provider: Any, stream_kwargs: dict[str, Any]) -> dict[str, Any]:
    return build_provider_tool_context_trace_from_request(
        provider=resolve_openai_compatible_provider_name(provider),
        provider_variant="openai_chat_completions_stream",
        model_name=getattr(provider, "model", None),
        request_payload=stream_kwargs,
        conversion_path="openai.chat.completions.create.kwargs.stream",
    )


def _build_thinking_event_from_delta(
    provider: Any,
    chunk: Any,
    delta: Any,
    emitted_reasoning_snippets: set[str],
) -> dict[str, Any] | None:
    reasoning_summary = provider._extract_reasoning_summary(getattr(delta, "reasoning", None))
    thinking_event = provider._build_thinking_event(reasoning_summary, emitted_reasoning_snippets)
    if thinking_event:
        return thinking_event

    choice_reasoning = getattr(chunk.choices[0], "reasoning", None)
    choice_summary = provider._extract_reasoning_summary(choice_reasoning)
    return provider._build_thinking_event(choice_summary, emitted_reasoning_snippets)
