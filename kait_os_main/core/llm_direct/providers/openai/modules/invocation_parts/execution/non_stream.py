"""Non-streaming OpenAI invocation flow."""

from __future__ import annotations

import asyncio
import json
import logging
import warnings
from typing import Any

from kait_os_main.core.common.token_usage import build_provider_tool_context_trace_from_request
from kait_os_main.core.llm_direct.message import Message
from kait_os_main.core.llm_direct.providers.common import build_openai_compat_assistant_content

from ....persistent_reasoning import (
    background_wait_budget_seconds,
    build_deadline_expiry_retry_kwargs,
    should_retry_persistent_deadline_expiry,
)
from ..runtime import (
    prepare_media_request,
    prepare_openai_request_kwargs,
    resolve_openai_compatible_provider_name,
)

logger = logging.getLogger(__name__)


async def run_non_stream_invoke(provider: Any, messages: list[Message]) -> Message:
    kwargs = prepare_openai_request_kwargs(
        provider,
        messages,
        stream_default=False,
        log_prefix="[OpenAI ainvoke]",
    )

    if provider._should_use_responses_api(messages):
        return await _invoke_via_responses_api(provider, kwargs)
    return await _invoke_via_chat_completions(provider, kwargs)


async def _invoke_via_responses_api(provider: Any, kwargs: dict[str, Any]) -> Message:
    video = await prepare_media_request(provider, kwargs)
    request_kwargs = provider._prepare_responses_kwargs(
        kwargs,
        allow_previous_response_id=True,
    )
    if video and not video.start(request_kwargs):
        video = None
    allow_previous_response_id = "previous_response_id" in request_kwargs
    logger.debug("[OpenAI ainvoke] Using Responses API for %s", provider.model)

    response, tool_context_trace = await _create_responses_with_retry(
        provider,
        kwargs=kwargs,
        request_kwargs=request_kwargs,
        allow_previous_response_id=allow_previous_response_id,
    )

    while video:
        follow, terminal = await video.advance(request_kwargs, response)
        if follow is None:
            response = terminal
            break
        request_kwargs = follow
        # Never recreate the initial response after a completed client read.
        response, tool_context_trace = await _create_responses_with_retry(
            provider, kwargs=kwargs, request_kwargs=request_kwargs, allow_previous_response_id=False,
        )

    content, tool_calls, metadata = provider._parse_responses_result(response)
    if tool_context_trace:
        metadata = dict(metadata or {})
        metadata["tool_context_trace"] = tool_context_trace
    response_id = provider._get_attr_or_item(response, "id")
    if response_id:
        metadata = dict(metadata or {})
        metadata["openai_response_id"] = response_id
    response_status = provider._get_attr_or_item(response, "status")
    if isinstance(response_status, str) and response_status.strip():
        metadata = dict(metadata or {})
        metadata["response_status"] = response_status.strip()
    service_tier = provider._get_attr_or_item(response, "service_tier")
    if isinstance(service_tier, str) and service_tier.strip():
        metadata = dict(metadata or {})
        metadata["service_tier"] = service_tier.strip()
    # status=incomplete일 때 reason(max_output_tokens 등)을 함께 노출해야
    # 애플리케이션이 reasoning 중 토큰 소진과 다른 미완료를 구분할 수 있다.
    incomplete_details = provider._get_attr_or_item(response, "incomplete_details")
    if incomplete_details is not None:
        incomplete_reason = provider._get_attr_or_item(incomplete_details, "reason")
        if isinstance(incomplete_reason, str) and incomplete_reason.strip():
            metadata = dict(metadata or {})
            metadata["incomplete_details"] = {"reason": incomplete_reason.strip()}
    # persisted reasoning: 응답의 effective reasoning.context(current_turn/all_turns)
    # 확인 계약. 요청 설정이 아니라 서버가 실제 사용한 모드다.
    response_reasoning = provider._get_attr_or_item(response, "reasoning")
    if response_reasoning is not None:
        effective_reasoning_context = provider._get_attr_or_item(response_reasoning, "context")
        if isinstance(effective_reasoning_context, str) and effective_reasoning_context.strip():
            metadata = dict(metadata or {})
            metadata["openai_reasoning_context"] = effective_reasoning_context.strip()
    system_fingerprint = provider._get_attr_or_item(response, "system_fingerprint")
    if isinstance(system_fingerprint, str) and system_fingerprint.strip():
        metadata = dict(metadata or {})
        metadata["system_fingerprint"] = system_fingerprint.strip()
    return Message.assistant(content=content, tool_calls=tool_calls, metadata=metadata)


_BACKGROUND_POLL_MAX_ATTEMPTS = 1200
_BACKGROUND_POLL_SECONDS = 1.0
_BACKGROUND_PENDING_STATUSES = frozenset({"queued", "in_progress"})
_BACKGROUND_TERMINAL_STATUSES = frozenset({"completed", "incomplete", "failed", "cancelled"})


async def _poll_background_response_until_terminal(
    provider: Any,
    response: Any,
    *,
    request_kwargs: dict[str, Any] | None = None,
) -> Any:
    """Poll a background Responses API response until it reaches a terminal status.

    With ``background: true`` the create call returns immediately with status
    ``queued``/``in_progress``; the final result is owned by
    ``responses.retrieve`` until the response completes (or ends
    incomplete/failed/cancelled).

    Persistent reasoning requests may run the full 24h deadline, so their poll
    budget covers that window instead of the ordinary short cap.
    """
    status = str(provider._get_attr_or_item(response, "status") or "").strip().lower()
    if status not in _BACKGROUND_PENDING_STATUSES:
        return response

    response_id = provider._get_attr_or_item(response, "id")
    if not isinstance(response_id, str) or not response_id.strip():
        logger.warning("[OpenAI ainvoke] background response missing id; returning initial snapshot")
        return response

    retrieve = getattr(getattr(provider.client, "responses", None), "retrieve", None)
    if retrieve is None:
        logger.warning(
            "[OpenAI ainvoke] background response %s pending but responses.retrieve unavailable",
            response_id,
        )
        return response

    wait_budget_seconds = background_wait_budget_seconds(request_kwargs)
    max_attempts = (
        _BACKGROUND_POLL_MAX_ATTEMPTS
        if wait_budget_seconds is None
        else max(_BACKGROUND_POLL_MAX_ATTEMPTS, int(wait_budget_seconds / _BACKGROUND_POLL_SECONDS))
    )
    for attempt in range(1, max_attempts + 1):
        await asyncio.sleep(_BACKGROUND_POLL_SECONDS)
        response = await retrieve(response_id, stream=False)
        status = str(provider._get_attr_or_item(response, "status") or "").strip().lower()
        if status in _BACKGROUND_TERMINAL_STATUSES:
            logger.info(
                "[OpenAI ainvoke] background response %s reached terminal status=%s after %d polls",
                response_id,
                status,
                attempt,
            )
            return response
        if status not in _BACKGROUND_PENDING_STATUSES:
            logger.warning(
                "[OpenAI ainvoke] background response %s returned unexpected status=%s; stopping poll",
                response_id,
                status,
            )
            return response

    logger.warning(
        "[OpenAI ainvoke] background response %s still pending after %d polls",
        response_id,
        max_attempts,
    )
    return response


async def _create_responses_with_retry(
    provider: Any,
    *,
    kwargs: dict[str, Any],
    request_kwargs: dict[str, Any],
    allow_previous_response_id: bool,
) -> tuple[Any, dict[str, Any]]:
    tool_context_trace = _build_openai_tool_context_trace(
        provider,
        request_kwargs,
        provider_variant="openai_responses",
        conversion_path="openai.responses.create.kwargs",
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            response = await provider.client.responses.create(**request_kwargs)
        if request_kwargs.get("background") is True:
            response = await _poll_background_response_until_terminal(
                provider, response, request_kwargs=request_kwargs
            )
        return response, tool_context_trace
    except Exception as error:
        if should_retry_persistent_deadline_expiry(request_kwargs, error):
            retry_kwargs = build_deadline_expiry_retry_kwargs(request_kwargs)
            if retry_kwargs is not None:
                logger.warning(
                    "[OpenAI] Persistent reasoning deadline expired; retrying once with "
                    "the tool result followed by a configuration_update item in the same input."
                )
                retry_tool_context_trace = _build_openai_tool_context_trace(
                    provider,
                    retry_kwargs,
                    provider_variant="openai_responses",
                    conversion_path="openai.responses.create.kwargs.retry_after_deadline_expiry",
                )
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    response = await provider.client.responses.create(**retry_kwargs)
                if retry_kwargs.get("background") is True:
                    response = await _poll_background_response_until_terminal(
                        provider, response, request_kwargs=retry_kwargs
                    )
                return response, retry_tool_context_trace
        if allow_previous_response_id and provider._is_previous_response_context_miss_error(error):
            logger.warning(
                "[OpenAI] previous_response_id context miss detected. "
                "Retrying with full input history (without previous_response_id)."
            )
            retry_kwargs = provider._prepare_responses_kwargs(
                kwargs,
                allow_previous_response_id=False,
            )
            retry_tool_context_trace = _build_openai_tool_context_trace(
                provider,
                retry_kwargs,
                provider_variant="openai_responses",
                conversion_path="openai.responses.create.kwargs.retry_without_previous_response_id",
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                response = await provider.client.responses.create(**retry_kwargs)
            if retry_kwargs.get("background") is True:
                response = await _poll_background_response_until_terminal(
                    provider, response, request_kwargs=retry_kwargs
                )
            return response, retry_tool_context_trace
        raise


async def _invoke_via_chat_completions(provider: Any, kwargs: dict[str, Any]) -> Message:
    kwargs["stream"] = False
    if provider.config.get("disable_parallel_tool_use"):
        kwargs["parallel_tool_calls"] = False
        logger.debug("[OpenAI] Disabled parallel_tool_calls for Chat Completions (non-stream)")

    tool_context_trace = _build_openai_tool_context_trace(
        provider,
        kwargs,
        provider_variant="openai_chat_completions",
        conversion_path="openai.chat.completions.create.kwargs",
    )
    response = await provider.client.chat.completions.create(**kwargs)

    return _build_chat_completion_message(provider, response, tool_context_trace=tool_context_trace)


def _build_openai_tool_context_trace(
    provider: Any,
    request_kwargs: dict[str, Any],
    *,
    provider_variant: str,
    conversion_path: str,
) -> dict[str, Any]:
    return build_provider_tool_context_trace_from_request(
        provider=resolve_openai_compatible_provider_name(provider),
        provider_variant=provider_variant,
        model_name=getattr(provider, "model", None),
        request_payload=request_kwargs,
        conversion_path=conversion_path,
    )


def _build_chat_completion_message(
    provider: Any,
    response: Any,
    *,
    tool_context_trace: dict[str, Any] | None = None,
) -> Message:
    usage = getattr(response, "usage", None)
    usage_dict = _extract_usage_dict(usage)

    choices = getattr(response, "choices", None)
    if not isinstance(choices, list) or not choices:
        logger.info("[OpenAI] Non-stream response returned empty choices; treating as normal no-op.")
        metadata = {"usage": usage_dict} if usage_dict else {}
        if tool_context_trace:
            metadata["tool_context_trace"] = tool_context_trace
        metadata = metadata or None
        return Message(
            role="assistant",
            content="",
            tool_calls=None,
            metadata=metadata,
        )

    message_obj = getattr(choices[0], "message", None)
    if message_obj is None:
        logger.info("[OpenAI] Non-stream response missing first choice message; treating as normal no-op.")
        metadata = {"usage": usage_dict} if usage_dict else {}
        if tool_context_trace:
            metadata["tool_context_trace"] = tool_context_trace
        metadata = metadata or None
        return Message(
            role="assistant",
            content="",
            tool_calls=None,
            metadata=metadata,
        )

    tool_calls = _parse_chat_completion_tool_calls(message_obj)

    reasoning_summary = provider._extract_reasoning_summary(getattr(message_obj, "reasoning", None))
    metadata: dict[str, Any] = {}
    if usage_dict:
        metadata["usage"] = usage_dict
    if tool_context_trace:
        metadata["tool_context_trace"] = tool_context_trace

    service_tier = getattr(response, "service_tier", None)
    if isinstance(service_tier, str) and service_tier.strip():
        metadata["service_tier"] = service_tier.strip()

    system_fingerprint = getattr(response, "system_fingerprint", None)
    if isinstance(system_fingerprint, str) and system_fingerprint.strip():
        metadata["system_fingerprint"] = system_fingerprint.strip()

    return Message(
        role="assistant",
        content=build_openai_compat_assistant_content(
            message_obj.content,
            tool_calls,
            thinking=reasoning_summary,
            provider="openai",
        ),
        tool_calls=tool_calls,
        metadata=metadata or None,
    )


def _parse_chat_completion_tool_calls(message_obj: Any) -> list[dict[str, Any]] | None:
    if not hasattr(message_obj, "tool_calls") or not message_obj.tool_calls:
        return None

    return [
        {
            "id": tool_call.id,
            "name": tool_call.function.name,
            "args": json.loads(tool_call.function.arguments),
        }
        for tool_call in message_obj.tool_calls
    ]


def _extract_usage_dict(usage: Any) -> dict[str, int]:
    if not usage:
        return {}

    prompt_tokens = getattr(usage, "prompt_tokens", 0)
    completion_tokens = getattr(usage, "completion_tokens", 0)
    total_tokens = getattr(usage, "total_tokens", 0)

    cached_tokens = 0
    cache_write_tokens = 0
    prompt_tokens_details = getattr(usage, "prompt_tokens_details", None)
    if prompt_tokens_details:
        cached_tokens = getattr(prompt_tokens_details, "cached_tokens", 0)
        # GPT-5.6+: cache write는 1.25배 과금이며 cache_write_tokens로 보고된다.
        cache_write_tokens = getattr(prompt_tokens_details, "cache_write_tokens", 0) or 0

    if cached_tokens > 0:
        logger.info(
            "[OpenAI Usage] 💰 CACHE HIT! Input: %s (Cached: %s), Output: %s, Total: %s",
            prompt_tokens,
            cached_tokens,
            completion_tokens,
            total_tokens,
        )
    else:
        logger.debug(
            "[OpenAI Usage] Input: %s, Output: %s, Total: %s",
            prompt_tokens,
            completion_tokens,
            total_tokens,
        )

    usage_dict = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_tokens,
    }
    if cache_write_tokens:
        usage_dict["cache_write_tokens"] = cache_write_tokens
    return usage_dict
