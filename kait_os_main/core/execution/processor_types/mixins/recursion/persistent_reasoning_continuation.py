"""Automatic continuation after a persistent-reasoning deadline expiry.

The provider reports an expired reasoning deadline as ``status=incomplete`` with
``incomplete_details.reason == "reasoning_deadline_exceeded"``. The documented
remedy is to renew the deadline with a ``configuration_update`` input item and
continue the unfinished turn. This module owns the detection, the renewal
message, and the continuation budget; the executor owns the loop mutations and
the loop runner owns slot allocation.

Budget contract (owner decision 2026-12-18):
- absent config -> unlimited (continue until the goal is carried through)
- ``false`` -> disabled
- positive integer -> hard cap on continuation attempts
- ``0`` or negative -> unlimited, the same sentinel ``max_iterations`` uses
"""
from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.llm_direct.providers.openai.persistent_reasoning import (
    INCOMPLETE_REASON_DEADLINE_EXCEEDED,
    build_configuration_update_item,
)
from kait_os_main.schemas.message import Message

PERSISTENT_REASONING_DEADLINE_CONTINUATION_PROMPT = (
    "The previous response stopped because the persistent reasoning deadline expired. "
    "The deadline has been renewed for another 24 hours. Continue the unfinished task "
    "from where it stopped; do not restart work that is already complete."
)

# Nested under ``reasoning`` in the provider manifest, with a flat alias for
# callers that set processor config directly.
PERSISTENT_REASONING_CONTINUATION_CONFIG_KEYS = (
    "persistent_deadline_continuations",
    "max_persistent_deadline_continuations",
)

# A provider that keeps returning an empty deadline-expired response would spin
# forever under the unlimited default; stop after this many consecutive
# no-progress continuations and let the normal terminal path preserve output.
DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS = 3


def _config_scopes(processor_config: Any) -> list[dict[str, Any]]:
    scopes: list[dict[str, Any]] = []
    if not isinstance(processor_config, dict):
        return scopes
    scopes.append(processor_config)
    reasoning = processor_config.get("reasoning")
    if isinstance(reasoning, dict):
        scopes.append(reasoning)
        persistent = reasoning.get("persistent")
        if isinstance(persistent, dict):
            scopes.append(persistent)
    return scopes


def resolve_continuation_budget(processor_config: Any) -> int | None:
    """Resolve the continuation cap; ``None`` means unlimited."""
    for scope in _config_scopes(processor_config):
        for key in PERSISTENT_REASONING_CONTINUATION_CONFIG_KEYS:
            if key not in scope:
                continue
            raw_value = scope.get(key)
            if isinstance(raw_value, bool):
                return None if raw_value else 0
            if raw_value is None:
                return None
            try:
                parsed = int(raw_value)
            except (TypeError, ValueError):
                return None
            return parsed if parsed > 0 else None
    return None


def metadata_is_deadline_exceeded_incomplete(metadata: Any) -> bool:
    """True for the provider's expired-deadline terminal response."""
    if not isinstance(metadata, dict):
        return False
    status = str(metadata.get("response_status") or "").strip().lower()
    if status != "incomplete":
        return False
    details = metadata.get("incomplete_details")
    if not isinstance(details, dict):
        return False
    reason = str(details.get("reason") or "").strip()
    return reason == INCOMPLETE_REASON_DEADLINE_EXCEEDED


def message_is_continuation(message: object | None) -> bool:
    metadata = getattr(message, "metadata", None)
    return bool(
        isinstance(metadata, dict)
        and metadata.get("runtime_transition_reason")
        == RuntimeTransitionReason.PERSISTENT_REASONING_DEADLINE_CONTINUATION.value
    )


def message_attempt(message: object | None) -> int | None:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    raw_attempt = metadata.get("continuation_attempt")
    try:
        attempt = int(raw_attempt)
    except (TypeError, ValueError):
        return None
    return attempt if attempt > 0 else None


def build_continuation_message(*, attempt: int) -> Message:
    """Renewal message: instruction text plus the ``configuration_update`` item.

    The item is a direct Responses input item; the OpenAI formatter emits it in
    place, so the renewal travels in the same input array as the replayed
    history, which is the documented remedy.
    """
    return Message(
        role="user",
        content=[
            {
                "type": "text",
                "text": f"{PERSISTENT_REASONING_DEADLINE_CONTINUATION_PROMPT} Continuation attempt: {attempt}.",
            },
            build_configuration_update_item(),
        ],
        metadata={
            "kait_runtime_internal": True,
            "exclude_from_final_context": True,
            "exclude_from_canonical_turn_transcript": True,
            "exclude_from_compaction_original_user_prompt": True,
            "runtime_transition_reason": (
                RuntimeTransitionReason.PERSISTENT_REASONING_DEADLINE_CONTINUATION.value
            ),
            "runtime_internal_kind": "persistent_reasoning_deadline_continuation",
            "continuation_attempt": attempt,
        },
    )


__all__ = [
    "PERSISTENT_REASONING_DEADLINE_CONTINUATION_PROMPT",
    "PERSISTENT_REASONING_CONTINUATION_CONFIG_KEYS",
    "DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS",
    "resolve_continuation_budget",
    "metadata_is_deadline_exceeded_incomplete",
    "message_is_continuation",
    "message_attempt",
    "build_continuation_message",
]
