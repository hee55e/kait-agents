"""Detached provider prompt assembly and caller-owned trim projection cache.

The pipeline owns retry/adoption decisions; this module prepares provider-only
copies through existing projection, sanitization, provenance and asset owners.
"""
from __future__ import annotations

import copy
import logging
from collections.abc import MutableMapping
from dataclasses import replace
from typing import cast

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.handlers.multimodal import MultimodalHandler
from kait_os_main.core.common.history_compaction import project_prompt_messages_for_model
from kait_os_main.core.common.session_compaction_provenance import (
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.typed_contracts import PromptProjectionState
from kait_os_main.core.context.message_timestamps import (
    MESSAGE_TIMING, STEERING_BUBBLE_TIME, message_timing_label, user_input_envelope,
)
from kait_os_main.core.context.user_prompt_boundary import carry_boundary
from kait_os_main.core.execution.processor_types.mixins.recursion.sanitization import (
    get_tool_turn_repair_observability,
    sanitize_message_history,
)
from kait_os_main.core.execution.processor_types.llm.provider_image_projection import (
    HISTORY_IMAGE_PROJECTION_CONFIG_KEY,
    project_historical_observation_images,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value

# Preserve the existing observability channel while moving its projection producer.
logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.execution_pipeline")
# quality-gate: allow-deepcopy because=Seven existing copies moved unchanged from execution_pipeline; source/cache/provider nested snapshots require isolation, including arbitrary Message extension values. No new copy operation.


def _is_text_content_part(value: object) -> bool:
    return (
        isinstance(value, dict)
        and str(value.get("type") or "").strip().lower() == ContentPartType.TEXT.value
        and isinstance(value.get("text"), str)
    )


def _budget_text_content(value: str, *, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    from kait_os_main.core.common.tool_result_summary import truncate_tool_result_text_for_model_context

    return truncate_tool_result_text_for_model_context(value, max_chars=max_chars)


def _budget_tool_content_parts(content: list[object], *, max_chars: int) -> list[object]:
    text_chunks: list[str] = []
    for item in content:
        if _is_text_content_part(item):
            text_chunks.append(str(item.get("text") or ""))
        elif isinstance(item, str):
            text_chunks.append(item)

    full_text = " ".join(chunk for chunk in text_chunks if chunk)
    if len(full_text) <= max_chars:
        return content

    budgeted_text = _budget_text_content(full_text, max_chars=max_chars)
    budgeted_parts: list[object] = []
    inserted_text = False
    for item in content:
        if _is_text_content_part(item) or isinstance(item, str):
            if not inserted_text:
                if isinstance(item, dict):
                    text_part = dict(item)
                    text_part["text"] = budgeted_text
                    budgeted_parts.append(text_part)
                else:
                    budgeted_parts.append({"type": ContentPartType.TEXT.value, "text": budgeted_text})
                inserted_text = True
            continue
        budgeted_parts.append(item)
    return budgeted_parts


def _budget_tool_result_content(content: object, *, max_chars: int) -> object:
    if isinstance(content, str):
        return _budget_text_content(content, max_chars=max_chars)

    if isinstance(content, list):
        return _budget_tool_content_parts(content, max_chars=max_chars)

    if _is_text_content_part(content):
        text = str(content.get("text") or "")
        budgeted_text = _budget_text_content(text, max_chars=max_chars)
        if budgeted_text == text:
            return content
        budgeted_part = dict(content)
        budgeted_part["text"] = budgeted_text
        return budgeted_part

    if isinstance(content, dict) and "content" in content:
        budgeted_nested = _budget_tool_result_content(content.get("content"), max_chars=max_chars)
        if budgeted_nested is content.get("content"):
            return content
        budgeted_content = dict(content)
        budgeted_content["content"] = budgeted_nested
        return budgeted_content

    return content


def _apply_tool_result_budget(
    *,
    messages: list[Message],
    processor_config: dict[str, object],
) -> None:
    max_chars = processor_config.get("tool_result_budget_chars")
    if not isinstance(max_chars, int) or max_chars <= 0:
        return

    for message in messages:
        if str(getattr(message, "role", "") or "").strip().lower() != "tool":
            continue
        content = getattr(message, "content", None)
        try:
            from kait_os_main.core.common.content import extract_text

            text = str(content or "") if isinstance(content, str) else extract_text(content)
        except Exception:
            text = None
        if not isinstance(text, str) or len(text) <= max_chars:
            continue

        message.content = _budget_tool_result_content(
            content,
            max_chars=max_chars,
        )


def apply_compaction_source_tool_budget(
    *,
    messages: list[Message],
    processor_config: dict[str, object] | None,
) -> list[Message]:
    """Apply the provider call's tool-result cap to a compaction source clone.

    The system prompt tells the model these rows are the exact model-visible
    compaction candidate, but the provider call caps long tool results before the
    model sees them. A source clone must get the same cap, or text the live call
    had hidden reappears in the capsule (reported 2026-11-24). Only the caller's
    clone is mutated; the caller's own messages keep their identity for summary
    injection. Returns the same list object for call-site chaining.
    """
    _apply_tool_result_budget(
        messages=messages,
        processor_config=processor_config if isinstance(processor_config, dict) else {},
    )
    return messages


def _apply_history_snip(
    *,
    messages: list[Message],
    processor_config: dict[str, object],
) -> None:
    threshold = processor_config.get("history_snip_message_threshold")
    if not isinstance(threshold, int) or threshold <= 0:
        return
    total_messages = len(messages)
    if total_messages <= threshold:
        return

    keep_recent = processor_config.get("history_snip_keep_recent_messages")
    if not isinstance(keep_recent, int) or keep_recent <= 0:
        keep_recent = 12

    recent_floor = max(total_messages - keep_recent, 0)
    protected_indexes: set[int] = set()
    if messages and str(getattr(messages[0], "role", "") or "").strip().lower() == "system":
        protected_indexes.add(0)
    for idx in range(total_messages - 1, -1, -1):
        if str(getattr(messages[idx], "role", "") or "").strip().lower() == "user":
            protected_indexes.add(idx)
            break

    drop_budget = max(total_messages - threshold, 0)
    if drop_budget <= 0:
        return

    removable_indexes: list[int] = []
    for idx, message in enumerate(messages):
        if idx in protected_indexes or idx >= recent_floor:
            continue
        if str(getattr(message, "role", "") or "").strip().lower() != "assistant":
            continue
        if getattr(message, "tool_calls", None):
            continue
        removable_indexes.append(idx)

    if not removable_indexes:
        return

    remove_indexes = set(removable_indexes[:drop_budget])
    if not remove_indexes:
        return
    messages[:] = [message for idx, message in enumerate(messages) if idx not in remove_indexes]


def _apply_request_local_previous_response_policy(
    messages: list[Message],
    *,
    processor_config: dict[str, object],
) -> None:
    if not bool(processor_config.get("disable_previous_response_id")) or not messages:
        return
    for message in messages:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        metadata.pop("openai_previous_response_id", None)
        metadata.pop("previous_response_id", None)
    last_message = messages[-1]
    metadata = getattr(last_message, "metadata", None)
    request_metadata = (
        {key: clone_json_value(value) for key, value in metadata.items()}
        if isinstance(metadata, dict)
        else {}
    )
    request_metadata["disable_previous_response_id"] = True
    last_message.metadata = request_metadata


def render_message_timing_for_transport(messages: list[Message]) -> list[Message]:
    """Materialize dividers only after trimming, never as replayable assistant words."""
    if not any(MESSAGE_TIMING in (message.metadata or {}) for message in messages):
        return messages
    rendered = []
    for message in messages:
        label = message_timing_label(role=message.role, metadata=message.metadata, tool_calls=message.tool_calls)
        if label is not None:
            rendered.append(Message.user(label, metadata={"runtime_internal": True}))
            message = carry_boundary(message, replace(message, metadata={
                key: value for key, value in (message.metadata or {}).items() if key != MESSAGE_TIMING
            }))
        rendered.append(message)
    return rendered


def _clone_messages_for_provider_call(messages: list[Message]) -> list[Message]:
    cloned: list[Message] = []
    for message in messages:
        clone = Message(
            role=message.role,
            content=copy.deepcopy(message.content),
            tool_calls=copy.deepcopy(message.tool_calls) if message.tool_calls is not None else None,
            tool_call_id=message.tool_call_id,
            name=message.name,
            metadata=copy.deepcopy(message.metadata) if message.metadata is not None else None,
            is_error=message.is_error,
            tools=copy.deepcopy(message.tools) if message.tools is not None else None,
        )
        carry_boundary(message, clone)
        if clone.role == "user" and clone.metadata and STEERING_BUBBLE_TIME in clone.metadata:
            # Consume the marker before budgeting, so cached copies and retries
            # cannot add a second envelope or treat literal user XML as layout.
            timestamp = clone.metadata.pop(STEERING_BUBBLE_TIME)
            if timestamp and MESSAGE_TIMING not in clone.metadata:
                clone.metadata[MESSAGE_TIMING] = timestamp
                clone.content = user_input_envelope(clone.content)
        # A compacted-away user input no longer carries late context. The
        # adopted user-role summary may carry it on the detached request only.
        if message.role == "user" and getattr(message, "_pin_suffix", None):
            clone.content.extend(copy.deepcopy(message._pin_suffix))
        cloned.append(
            propagate_runtime_owned_session_compaction_summary_provenance(
                message,
                clone,
            )
        )
    return cloned


def _trim_projection_cache_enabled(processor_config: dict[str, object] | None) -> bool:
    cfg = processor_config if isinstance(processor_config, dict) else {}
    token_settings = cfg.get("token_settings") if isinstance(cfg.get("token_settings"), dict) else {}
    raw = cfg.get("trim_projection_cache_enabled", token_settings.get("trim_projection_cache_enabled"))
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"0", "false", "no", "off", "disabled"}


def _trim_projection_config_signature(processor_config: dict[str, object] | None) -> tuple[object, ...]:
    cfg = processor_config if isinstance(processor_config, dict) else {}
    token_settings = cfg.get("token_settings") if isinstance(cfg.get("token_settings"), dict) else {}
    return (
        cfg.get("overflow_recovery_mode"),
        bool(cfg.get("disable_previous_response_id")),
        cfg.get("_delegated_work_tail_reserve_tokens"),
        cfg.get("tool_result_budget_chars"),
        cfg.get("history_snip_message_threshold"),
        cfg.get("history_snip_keep_recent_messages"),
        cfg.get("trim_profile"),
        cfg.get("history_trim_profile"),
        token_settings.get("trim_profile"),
        token_settings.get("history_trim_profile"),
        repr(token_settings.get("trim_ontology")),
        repr(cfg.get(HISTORY_IMAGE_PROJECTION_CONFIG_KEY)),
        repr(cfg.get("_request_token_footprint")),
    )


def _trim_projection_source_signature(messages: list[Message], *, snapshot: bool = True) -> tuple[object, ...]:
    """Build the cache-validity signature for the trimmed prompt prefix.

    The stored signature must be a deep snapshot (``snapshot=True``) so later
    in-place mutation of live messages cannot alias into it. Validity checks
    only compare structural equality, and ``deepcopy(x) == x`` for the
    JSON-shaped payloads this cache accepts, so the read path passes
    ``snapshot=False`` to compare live references without copying the whole
    prompt prefix on every provider call.
    """
    signature: list[object] = []
    for message in messages:
        content = getattr(message, "content", None)
        tool_calls = getattr(message, "tool_calls", None)
        metadata = getattr(message, "metadata", None)
        tools = getattr(message, "tools", None)
        signature.append(
            (
                id(message),
                getattr(message, "role", None),
                copy.deepcopy(content) if snapshot else content,
                copy.deepcopy(tool_calls) if snapshot else tool_calls,
                getattr(message, "tool_call_id", None),
                getattr(message, "name", None),
                copy.deepcopy(metadata) if snapshot else metadata,
                getattr(message, "is_error", False),
                copy.deepcopy(tools) if snapshot else tools,
            )
        )
    return tuple(signature)


def _messages_are_text_only_for_projection_cache(messages: list[Message]) -> bool:
    for message in messages:
        content = getattr(message, "content", None)
        if content is None or isinstance(content, str):
            continue
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    return False
                part_type = str(part.get("type") or "text").strip().lower()
                if part_type != "text":
                    return False
            continue
        return False
    return True


def _invalidate_projection_state(projection_state: PromptProjectionState) -> None:
    """Drop the cached trim projection; the next provider call rebuilds from source."""
    cast("MutableMapping[str, object]", projection_state).clear()


async def _resolve_provider_call_local_assets(messages: list[Message]) -> None:
    """Resolve local assets only on the detached provider working copy."""
    await MultimodalHandler.resolve_local_assets(messages)


async def _try_build_provider_call_messages_from_projection_state(
    *,
    messages: list[Message],
    processor_config: dict[str, object],
    projection_state: PromptProjectionState | None,
    trace_context: dict[str, object] | None = None,
) -> list[Message] | None:
    if not isinstance(projection_state, dict) or not projection_state:
        return None
    source_count = projection_state.get("source_count")
    cached_messages = projection_state.get("messages")
    cached_source_ids = projection_state.get("source_ids")
    cached_source_signature = projection_state.get("source_signature")
    if not isinstance(source_count, int) or source_count < 0 or source_count > len(messages):
        _invalidate_projection_state(projection_state)
        return None
    if not isinstance(cached_messages, list):
        _invalidate_projection_state(projection_state)
        return None
    expected_signature = _trim_projection_config_signature(processor_config)
    if projection_state.get("config_signature") != expected_signature:
        _invalidate_projection_state(projection_state)
        return None
    current_source_ids = tuple(id(message) for message in messages[:source_count])
    if tuple(cached_source_ids or ()) != current_source_ids:
        _invalidate_projection_state(projection_state)
        return None
    current_source_signature = _trim_projection_source_signature(messages[:source_count], snapshot=False)
    if tuple(cached_source_signature or ()) != current_source_signature:
        _invalidate_projection_state(projection_state)
        return None

    cached_prefix = _clone_messages_for_provider_call(cached_messages)
    suffix_messages = _clone_messages_for_provider_call(messages[source_count:])
    provider_messages = [*cached_prefix, *suffix_messages]
    pre_summary = _summarize_messages_for_observability(provider_messages)
    _apply_tool_result_budget(messages=provider_messages, processor_config=processor_config)
    post_tool_budget_summary = _summarize_messages_for_observability(provider_messages)
    _apply_history_snip(messages=provider_messages, processor_config=processor_config)
    post_history_snip_summary = _summarize_messages_for_observability(provider_messages)
    projected_messages = project_prompt_messages_for_model(provider_messages)
    projected_summary = _summarize_messages_for_observability(projected_messages)
    trace_payload = dict(trace_context or {})
    trace_payload["trim_projection_cache"] = "hit"
    trace_payload["trim_projection_source_count"] = source_count
    trace_payload["trim_projection_suffix_count"] = len(suffix_messages)
    sanitized_messages = sanitize_message_history(projected_messages, trace_context=trace_payload)
    _apply_request_local_previous_response_policy(
        sanitized_messages,
        processor_config=processor_config,
    )
    sanitized_summary = _summarize_messages_for_observability(sanitized_messages)
    repair_observability = get_tool_turn_repair_observability(sanitized_messages)
    logger.info(
        "[ProviderCallMessages] trim_projection_cache=hit source_count=%s suffix=%s pre=%s post_tool_budget=%s post_history_snip=%s projected=%s sanitized=%s repairs=%s trace_context=%s",
        source_count,
        len(suffix_messages),
        pre_summary,
        post_tool_budget_summary,
        post_history_snip_summary,
        projected_summary,
        sanitized_summary,
        repair_observability,
        trace_payload,
    )
    await _resolve_provider_call_local_assets(sanitized_messages)
    image_config = processor_config.get(HISTORY_IMAGE_PROJECTION_CONFIG_KEY)
    project_historical_observation_images(
        sanitized_messages,
        image_config=image_config if isinstance(image_config, dict) else {},
    )
    return sanitized_messages


def _remember_provider_prompt_projection_state(
    *,
    projection_state: PromptProjectionState | None,
    source_messages: list[Message],
    call_messages: list[Message],
    processor_config: dict[str, object],
    model_name: str,
    prompt_budget: int | None,
    total_tokens: int | None,
) -> None:
    if not isinstance(projection_state, dict):
        return
    if not _messages_are_text_only_for_projection_cache(call_messages):
        _invalidate_projection_state(projection_state)
        logger.info(
            "[ProviderCallMessages] trim_projection_cache=skip reason=non_text_content source_count=%s call_count=%s",
            len(source_messages),
            len(call_messages),
        )
        return
    _invalidate_projection_state(projection_state)
    projection_state.update(
        {
            "source_count": len(source_messages),
            "source_ids": tuple(id(message) for message in source_messages),
            "source_signature": _trim_projection_source_signature(source_messages),
            "messages": _clone_messages_for_provider_call(call_messages),
            "config_signature": _trim_projection_config_signature(processor_config),
            "model_name": model_name,
            "prompt_budget": prompt_budget,
            "total_tokens": total_tokens,
        }
    )
    logger.info(
        "[ProviderCallMessages] trim_projection_cache=stored source_count=%s call_count=%s total_tokens=%s prompt_budget=%s",
        len(source_messages),
        len(call_messages),
        total_tokens,
        prompt_budget,
    )


def _summarize_messages_for_observability(messages: list[Message]) -> dict[str, object]:
    role_counts: dict[str, int] = {}
    tool_call_messages = 0
    tool_result_messages = 0
    content_parts = 0
    non_text_parts = 0
    for message in messages:
        role = str(getattr(message, "role", "") or "unknown").strip().lower() or "unknown"
        role_counts[role] = role_counts.get(role, 0) + 1
        tool_calls = getattr(message, "tool_calls", None)
        if isinstance(tool_calls, list) and tool_calls:
            tool_call_messages += 1
        if role == "tool" or getattr(message, "tool_call_id", None):
            tool_result_messages += 1
        parts = getattr(message, "content", None) or []
        if isinstance(parts, list):
            content_parts += len(parts)
            for part in parts:
                if isinstance(part, dict) and str(part.get("type") or "text").strip().lower() != "text":
                    non_text_parts += 1
    return {
        "messages": len(messages),
        "role_counts": role_counts,
        "tool_call_messages": tool_call_messages,
        "tool_result_messages": tool_result_messages,
        "content_parts": content_parts,
        "non_text_parts": non_text_parts,
    }


async def _build_provider_call_messages(
    *,
    messages: list[Message],
    processor_config: dict[str, object],
    trace_context: dict[str, object] | None = None,
) -> list[Message]:
    provider_messages = _clone_messages_for_provider_call(messages)
    pre_summary = _summarize_messages_for_observability(provider_messages)
    _apply_tool_result_budget(messages=provider_messages, processor_config=processor_config)
    post_tool_budget_summary = _summarize_messages_for_observability(provider_messages)
    _apply_history_snip(messages=provider_messages, processor_config=processor_config)
    post_history_snip_summary = _summarize_messages_for_observability(provider_messages)
    projected_messages = project_prompt_messages_for_model(provider_messages)
    projected_summary = _summarize_messages_for_observability(projected_messages)
    trace_payload = dict(trace_context or {})
    sanitized_messages = sanitize_message_history(projected_messages, trace_context=trace_payload)
    _apply_request_local_previous_response_policy(
        sanitized_messages,
        processor_config=processor_config,
    )
    sanitized_summary = _summarize_messages_for_observability(sanitized_messages)
    repair_observability = get_tool_turn_repair_observability(sanitized_messages)
    logger.info(
        "[ProviderCallMessages] pre=%s post_tool_budget=%s post_history_snip=%s projected=%s sanitized=%s repairs=%s trace_context=%s",
        pre_summary,
        post_tool_budget_summary,
        post_history_snip_summary,
        projected_summary,
        sanitized_summary,
        repair_observability,
        trace_payload,
    )
    await _resolve_provider_call_local_assets(sanitized_messages)
    image_config = processor_config.get(HISTORY_IMAGE_PROJECTION_CONFIG_KEY)
    project_historical_observation_images(
        sanitized_messages,
        image_config=image_config if isinstance(image_config, dict) else {},
    )
    return sanitized_messages
