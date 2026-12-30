"""Model-only conversation timing; never part of a user or assistant utterance."""

from __future__ import annotations
import re
from datetime import UTC, datetime
from typing import Any
from kait_os_main.core.common.request_analytics import (
    RUNTIME_CARRIER_ACTOR_ORIGINS, RUNTIME_CONTINUATION_REQUEST_SOURCES, RUNTIME_CONTINUATION_SOURCE_PREFIX,
    normalize_request_source,
)
from kait_os_main.core.common.session_history_read_model import (
    extract_history_row_metadata,
    extract_history_row_role,
    has_explicit_terminal_assistant_finality,
    is_model_context_only_user_row,
    is_terminal_parent_worker_fact_continuation_metadata,
)
from kait_os_main.core.context.continuation_envelope import (
    is_queued_notification,
    synthetic_turn_start_source,
)

CHAT_TIMESTAMP_SETTING = "include_message_timestamps"
CURRENT_INPUT_TIMESTAMP = "current_turn_user_message_timestamp"
HISTORY_REPLAY_REQUIRED = "require_fresh_chat_history_replay"
TIMESTAMPED_MODEL_HISTORY = "timestamped_model_history"
MESSAGE_TIMING = "model_message_timing"
# Only on a raw live Message. Consumed once on the detached provider copy.
STEERING_BUBBLE_TIME = "model_live_steering_bubble_time"
CURRENT_INPUT_RECEIVED_AT = "model_current_input_received_at"
# The runtime suffix the live wire carried after ``</user_input>`` on the turn's
# user message. Stored beside the user's own words (never inside them) so the
# replayed prefix matches the live prefix byte for byte on the next turn.
USER_PROMPT_RUNTIME_SUFFIX = "user_prompt_runtime_suffix"
# Accepted only when reading retired prompt formats.
TIMING_SECTION = "kait_conversation_timing"
_LEGACY_COMPLETION_TAG = (
    r'[ \t]*<kait_message_metadata completed_at="\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z"[ \t]*/>[ \t]*'
)
_LEGACY_PREFIX = re.compile(rf'\A{_LEGACY_COMPLETION_TAG}(?:\r?\n|\Z)')
_LEGACY_SUFFIX = re.compile(rf'(?:\A|\r?\n){_LEGACY_COMPLETION_TAG}(?:\r?\n)?\Z')
MESSAGE_TIMESTAMP_POLICY = (
    "Conversation time labels describe the single utterance immediately after them. They are runtime data, "
    "not words spoken by either participant. Use them when timing or chronology is relevant; answer time "
    "questions naturally without reproducing the labels as reply formatting."
)


def message_timestamps_enabled(perception_config: Any, processor_config: Any = None) -> bool:
    config = (
        perception_config.get("chat_history_filter")
        if isinstance(perception_config, dict)
        else getattr(perception_config, "chat_history_filter", None)
    )
    if isinstance(processor_config, dict):
        saved = processor_config.get("chat_history_filter")
        if isinstance(saved, dict) and (CHAT_TIMESTAMP_SETTING in saved or saved.get("enabled") is False):
            return saved.get("enabled") is not False and saved.get(CHAT_TIMESTAMP_SETTING) is True
    return (
        isinstance(config, dict)
        and config.get("enabled") is not False
        and config.get(CHAT_TIMESTAMP_SETTING) is True
    )


def normalize_message_time(value: Any) -> str | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(UTC).isoformat(timespec="minutes").removesuffix("+00:00") + "Z"


def user_bubble_timestamp(row: dict[str, Any]) -> Any:
    metadata = extract_history_row_metadata(row)
    if (
        is_model_context_only_user_row(row)
        # A terminal worker row may be displayed in Studio. That exception
        # cannot confer a human bubble time or unlock a human prompt suffix.
        or is_terminal_parent_worker_fact_continuation_metadata(metadata)
        or metadata.get("synthetic") is True
        or metadata.get("is_meta") is True
        or metadata.get("exclude_from_compaction_original_user_prompt") is True
    ):
        return None
    return row.get("timestamp")


def owner_prompt_metadata(metadata: dict[str, Any], *, steering: bool = False) -> bool:
    """Reject conflicting layout evidence; never infer authority from a prompt."""
    actor = metadata.get("actor")
    if actor is not None and not (
        isinstance(actor, dict) and actor.get("kind") == "owner_user"
        and actor.get("origin", "human_input") == "human_input"
        and (not actor.get("account_id") or actor.get("account_id") == actor.get("id"))
    ):
        return False
    # request_source may identify a client surface (e.g. Studio), not the sender.
    source = normalize_request_source(metadata.get("request_source")) or ""
    if (metadata.get("source") not in (None, "", "human_input")
            or source in RUNTIME_CARRIER_ACTOR_ORIGINS or source.startswith(RUNTIME_CONTINUATION_SOURCE_PREFIX)
            or source in RUNTIME_CONTINUATION_REQUEST_SOURCES and not (
                steering and source == "execution_runner_input_injection_consumed")
            or metadata.get("visibility") == "model_context" or metadata.get("user_visible_projection") is False
            or any(metadata.get(k) for k in ("delegation", "synthetic", "is_meta", "runtime_internal",
                "worker_fact_terminal_parent_continuation", "exclude_from_compaction_original_user_prompt",
                "durable_actor_input_boundary", "projection_kind", "projection_source", "payload_kind"))):
        return False
    if steering:
        return (metadata.get("input_injection_owner") == "runtime_actor_input"
                and metadata.get("durable_owner_input_boundary") is True
                and metadata.get("canonical_turn_transcript_hint") == "steering_input"
                and bool(metadata.get("input_injection_id")))
    return not metadata.get("input_injection_owner")


def is_raw_owner_input(metadata: dict[str, Any], message_id: Any) -> bool:
    """Only raw personal rows with a matching layout or journal receipt skip legacy markup cleanup."""
    actor = metadata.get("actor")
    if not (message_id and isinstance(actor, dict) and actor.get("origin") == "human_input"
            and actor.get("id") and actor.get("account_id") == actor["id"]):
        return False
    if metadata.get("input_injection_owner"):
        return owner_prompt_metadata(metadata, steering=True)
    return stored_runtime_suffix(metadata, message_id) is not None and owner_prompt_metadata(metadata)


def user_input_envelope(content: list[Any], suffix: tuple[str, ...] = ()) -> list[Any]:
    return [
        {"type": "text", "text": "<user_input>"},
        *content,
        {"type": "text", "text": "</user_input>"},
        *({"type": "text", "text": part} for part in suffix),
    ]


def _strip_legacy_answer_edges(content: list[Any]) -> list[Any]:
    visible = [
        index for index, part in enumerate(content)
        if not (isinstance(part, dict) and (
            part.get("thought") or part.get("is_reasoning") or part.get("type") in {"thinking", "redacted_thinking"}
        ))
    ]
    # A Markdown fence may open and close in different text parts.
    if not visible or any(
        mark in str(content[index].get("text") or "")
        for index in visible if isinstance(content[index], dict)
        for mark in ("```", "~~~")
    ):
        return content
    cleaned = []
    for index, part in enumerate(content):
        text = part.get("text") if isinstance(part, dict) and part.get("type") == "text" else None
        if isinstance(text, str):
            stripped = _LEGACY_PREFIX.sub("", text) if index == visible[0] else text
            if index == visible[-1]:
                stripped = _LEGACY_SUFFIX.sub("", stripped)
            if stripped != text:
                if stripped.strip():
                    cleaned.append({**part, "text": stripped})
                continue
        cleaned.append(part)
    return cleaned or [{"type": "text", "text": ""}]


def project_history_timing(
    messages: list[dict[str, Any]],
    history: list[dict[str, Any]],
    *,
    durable_history: list[dict[str, Any]],
    enabled: bool,
) -> None:
    # Canonical replay can expand/reorder turns. Join by durable message identity.
    by_id: dict[tuple[str, str], Any] = {}
    suffix_rows: dict[str, dict[str, Any]] = {}
    legacy_assistant_ids: set[str] = set()
    for row in durable_history:
        if not row.get("message_id") or extract_history_row_role(row) != "assistant":
            continue
        identifier = str(row["message_id"])
        metadata = extract_history_row_metadata(row)
        if metadata.get(TIMESTAMPED_MODEL_HISTORY) is True:
            legacy_assistant_ids.add(identifier)
        if enabled and has_explicit_terminal_assistant_finality(metadata):
            by_id[("assistant", identifier)] = metadata["assistant_response_finality"].get("completed_at")
    for row in history:
        if row.get("message_id") and extract_history_row_role(row) == "user":
            identifier = str(row["message_id"])
            if enabled:
                by_id[("user", identifier)] = user_bubble_timestamp(row)
            metadata = extract_history_row_metadata(row)
            if USER_PROMPT_RUNTIME_SUFFIX in metadata:
                suffix_rows[identifier] = metadata

    for message in messages:
        role = message.get("role")
        identifier = str(message.get("message_id") or "")
        content = message.get("content")
        if role not in {"user", "assistant"} or message.get("tool_calls") or not isinstance(content, list):
            continue
        if role == "assistant":
            if any(isinstance(part, dict) and part.get("type") in {"tool_use", "tool_result"} for part in content):
                continue
            if identifier in legacy_assistant_ids and content:
                # Cleanup is only for the replay copy, including when timing is OFF.
                cleaned = _strip_legacy_answer_edges(content)
                if cleaned != content:
                    message["content"] = content = cleaned
        if not content or (not enabled and (role != "user" or identifier not in suffix_rows)):
            continue
        if extract_history_row_metadata(message).get("synthetic_history_conversion_failure") is True:
            continue
        if role == "assistant" and not any(isinstance(part, dict) and (
            (part.get("type") in {"text", "output_text"} and str(part.get("text") or "").strip())
            or part.get("type") in {"image", "image_url", "audio", "file"}
        ) and not (part.get("thought") or part.get("is_reasoning")) for part in content):
            continue
        timestamp = normalize_message_time(by_id.get((role, identifier)))
        stored_suffix = None
        if role == "user" and identifier in suffix_rows:
            metadata = suffix_rows[identifier]
            # A timestamp only controls the divider. Old timed rows may lack
            # actor records; never extend that fallback to untimed legacy rows.
            if (is_queued_notification(metadata, content) or synthetic_turn_start_source(metadata) or (
                owner_prompt_metadata(metadata) and (timestamp or is_raw_owner_input(metadata, identifier))
            )):
                stored_suffix = stored_runtime_suffix(metadata, identifier)
        if not timestamp and stored_suffix is None:
            continue
        if timestamp:
            message[MESSAGE_TIMING] = timestamp
        if role == "user":
            # Keep the replayable body identical to the original request. Timing is
            # never inside this envelope, including on the original request. The
            # turn-start runtime suffix follows the envelope exactly as it did on
            # the live wire; without it the replayed prefix diverges here and every
            # later cached token is lost. A queued continuation row has no timing
            # divider (synthetic/meta), but its frozen suffix still owns the live
            # envelope shape.
            message["content"] = user_input_envelope(content, stored_suffix or ())


def stored_runtime_suffix(metadata: dict[str, Any], message_id: Any) -> tuple[str, ...] | None:
    """None = no row-bound receipt; () = an envelope with no optional blocks."""
    snapshot = metadata.get(USER_PROMPT_RUNTIME_SUFFIX)
    if not message_id or not isinstance(snapshot, dict) or snapshot.get("message_id") != str(message_id):
        return None
    parts = snapshot.get("parts")
    if not isinstance(parts, list) or not all(isinstance(part, str) for part in parts):
        return None
    return tuple(parts)


def message_timing_label(*, role: Any, metadata: Any, tool_calls: Any = None) -> str | None:
    """One transport-only divider owned by the utterance immediately after it."""
    if role not in {"user", "assistant"} or tool_calls or not isinstance(metadata, dict):
        return None
    timestamp = normalize_message_time(metadata.get(MESSAGE_TIMING))
    if not timestamp:
        return None
    event = "user message received" if role == "user" else "assistant answer completed"
    return f"Conversation time — next {event}: {timestamp}"
