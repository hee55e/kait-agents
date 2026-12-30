from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.content import ensure_ucf
from kait_os_main.core.common.history_compaction import (
    has_completed_session_compaction_boundary,
    is_completed_session_compaction_summary_entry,
)
from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.session_compaction_summary_prompt import (
    is_compaction_summary_payload,
    normalize_compaction_summary_payload_metadata,
)
from kait_os_main.core.common.session_compaction_provenance import (
    mark_runtime_owned_session_compaction_summary,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.context.message_timestamps import MESSAGE_TIMING
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


def resolve_canonical_model_history_limit(processor_or_perception_config: Any) -> int:
    from kait_os_main.core.context.filters.history_parts.base.history_policy import resolve_history_limit

    perception_config = getattr(processor_or_perception_config, "perception_config", processor_or_perception_config)
    return resolve_history_limit(
        perception_config,
        filter_key="chat_history_filter",
        max_limit=1000,
        respect_pipeline_enabled=True,
        bounded_default_limit=0,
    )

_SUPPORTED_HISTORY_ROLES = {"system", "user", "assistant", "tool"}
_JSON_SERIALIZABLE_TYPES = (str, int, float, bool, list, dict, type(None))
_HISTORY_METADATA_ALLOWLIST = frozenset(
    {
        "payload_kind",
        "session_compaction_mode",
        "session_compaction_cutoff_order",
        "session_compaction_snapshot_id",
        "session_compaction_active_prompt_count",
        "synthetic",
        "canonical_turn_transcript",
        "canonical_turn_transcript_hint",
        "exclude_from_compaction_original_user_prompt",
        "input_injection_owner",
        "request_source",
        "durable_owner_input_boundary",
        "durable_actor_input_boundary",
        "recursion_occurrence_group",
        "recursion_occurrence_index",
        "recursion_occurrence_expected_rows",
        "recursion_tool_batch",
        "projection_kind",
        "projection_source",
        "ticket_id",
        "tool_call_id",
        "result_digest",
        "worker_fact_result_digest",
        "worker_fact_result_ssot",
        "actor",
        "is_meta",
        "visibility",
        "user_visible_projection",
        "skill_invocation",
    }
)


def _extract_tool_calls_from_content(content: Any) -> list[dict[str, Any]] | None:
    if not isinstance(content, list):
        return None

    tool_calls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_call_id = str(part.get("id") or part.get("tool_use_id") or "").strip()
        tool_name = str(part.get("name") or "").strip()
        if not tool_call_id or not tool_name or tool_call_id in seen_ids:
            continue
        seen_ids.add(tool_call_id)
        tool_args = part.get("input")
        if not isinstance(tool_args, dict):
            tool_args = {}
        tool_calls.append(
            {
                "id": tool_call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": tool_args},
            }
        )
    return tool_calls or None


def extract_history_messages_from_context(context_payload: Any) -> list[dict[str, Any]]:
    try:
        if hasattr(context_payload, "history_messages"):
            return list(getattr(context_payload, "history_messages", None) or [])
        if isinstance(context_payload, dict):
            history = context_payload.get("history_messages")
            if history:
                return list(history)
    except Exception as exc:
        logger.warning("[SessionCompactionContext] Failed to extract history_messages: %s", exc)
    return []


def _sanitize_metadata(raw_metadata: Any) -> dict[str, Any] | None:
    if not isinstance(raw_metadata, dict):
        return None

    metadata: dict[str, Any] = {}
    for key, value in raw_metadata.items():
        if isinstance(value, _JSON_SERIALIZABLE_TYPES):
            metadata[key] = value
            continue
        logger.debug(
            "[SessionCompactionContext] Skipping non-serializable metadata key '%s' of type %s",
            key,
            type(value).__name__,
        )
    return metadata or None


def _build_history_message_metadata(entry: dict[str, Any]) -> dict[str, Any] | None:
    raw_metadata = entry.get("metadata")
    if not isinstance(raw_metadata, dict):
        raw_metadata = entry.get("message_metadata")
    sanitized_metadata = _sanitize_metadata(raw_metadata) or {}
    metadata = {
        key: value
        for key, value in sanitized_metadata.items()
        if key in _HISTORY_METADATA_ALLOWLIST
    }
    if is_compaction_summary_payload(metadata=metadata, content=entry.get("content")):
        metadata = normalize_compaction_summary_payload_metadata(metadata)

    for source_key, target_key in (
        ("message_order", "history_message_order"),
        ("message_id", "history_message_id"),
        ("timestamp", "history_timestamp"),
        (MESSAGE_TIMING, MESSAGE_TIMING),
    ):
        value = entry.get(source_key)
        if value is not None:
            metadata[target_key] = value
    return metadata or None


def _build_message_from_history_entry(entry: dict[str, Any]) -> Message:
    role = entry.get("role")
    content = ensure_ucf(entry.get("content"))
    name = entry.get("name")
    metadata = _build_history_message_metadata(entry)
    if is_compaction_summary_payload(metadata=metadata, content=content):
        role = "user"

    is_completed_compaction_summary = is_completed_session_compaction_summary_entry(entry)

    def _with_runtime_provenance(message: Message) -> Message:
        if is_completed_compaction_summary:
            return mark_runtime_owned_session_compaction_summary(message)
        return message

    if role == "user":
        return _with_runtime_provenance(Message(role="user", content=content, name=name, metadata=metadata))
    if role == "assistant":
        tool_calls = entry.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            tool_calls = _extract_tool_calls_from_content(content)
        return _with_runtime_provenance(
            Message(
                role="assistant",
                content=content,
                tool_calls=tool_calls,
                name=name,
                metadata=metadata,
            )
        )
    if role == "tool":
        return _with_runtime_provenance(
            Message(
                role="tool",
                content=content,
                tool_call_id=entry.get("tool_call_id"),
                name=name,
                metadata=metadata,
            )
        )
    return _with_runtime_provenance(Message(role="system", content=content, metadata=metadata))


def _history_entry_fingerprint(entry: dict[str, Any]) -> str:
    metadata = _build_history_message_metadata(entry)
    fingerprint_payload = {
        "role": entry.get("role"),
        "content": ensure_ucf(entry.get("content")),
        "name": entry.get("name"),
        "tool_call_id": entry.get("tool_call_id"),
        "tool_calls": entry.get("tool_calls"),
        "metadata": metadata,
    }
    return safe_json_dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True)


def _project_filesystem_tool_content_for_model(content: Any) -> Any:
    """Compact filesystem mutation diffs only in model-visible tool content."""

    import json

    from kait_os_main.tools.handlers.filesystem.contracts import (
        project_filesystem_mutation_result_for_model,
    )
    from kait_os_main.utils.json_utils import clone_json_value

    if isinstance(content, dict):
        return project_filesystem_mutation_result_for_model(content)
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except (TypeError, ValueError):
            return content
        projected = project_filesystem_mutation_result_for_model(parsed)
        if projected is parsed:
            return content
        return safe_json_dumps(projected, ensure_ascii=False, sort_keys=True)
    if not isinstance(content, list):
        return content

    projected_parts = content
    for index, part in enumerate(content):
        if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() != "text":
            continue
        text = part.get("text")
        if not isinstance(text, str):
            continue
        projected_text = _project_filesystem_tool_content_for_model(text)
        if projected_text == text:
            continue
        if projected_parts is content:
            projected_parts = clone_json_value(content)
        projected_parts[index]["text"] = projected_text
    return projected_parts


def _content_has_canonical_file_diff(content: Any) -> bool:
    """Cheap check for a canonical filesystem file_diff inside a persisted tool row.

    Lets the model-visible history projection gate on the PRESENCE of the diff
    (which every filesystem mutation tool emits) rather than a hardcoded tool-name
    allowlist, so granular write_file/edit_file/patch_tx/move/copy rows are
    receipt-collapsed on history rebuild just like the file_ops union. Keeps the
    import/json.loads inside _project_filesystem_tool_content_for_model off the path
    for unrelated tool rows.
    """
    if isinstance(content, dict):
        data = content.get("data")
        if (
            isinstance(data, dict)
            and isinstance(data.get("file_diff"), dict)
            and data["file_diff"].get("type") == "file_diff"
        ):
            return True
        file_diff = content.get("file_diff")
        return isinstance(file_diff, dict) and file_diff.get("type") == "file_diff"
    if isinstance(content, str):
        return "file_diff" in content
    if isinstance(content, list):
        return any(
            isinstance(part, dict)
            and str(part.get("type") or "").strip().lower() == "text"
            and isinstance(part.get("text"), str)
            and "file_diff" in part["text"]
            for part in content
        )
    return False


def _project_model_visible_tool_row(entry: dict[str, Any]) -> dict[str, Any]:
    from kait_os_main.utils.json_utils import clone_json_value

    projected_entry = entry
    role = str(entry.get("role") or entry.get("sender_type") or "").strip().lower()
    if role == "tool" and _content_has_canonical_file_diff(entry.get("content")):
        projected_content = _project_filesystem_tool_content_for_model(entry.get("content"))
        if projected_content is not entry.get("content"):
            projected_entry = propagate_runtime_owned_session_compaction_summary_provenance(
                entry,
                clone_json_value(entry),
            )
            projected_entry["content"] = projected_content

    metadata_key = "message_metadata" if isinstance(entry.get("message_metadata"), dict) else "metadata"
    metadata = entry.get(metadata_key)
    transcript = metadata.get("canonical_turn_transcript") if isinstance(metadata, dict) else None
    if not isinstance(transcript, list):
        return projected_entry

    projected_transcript = [
        _project_model_visible_tool_row(item) if isinstance(item, dict) else item
        for item in transcript
    ]
    if all(projected is original for projected, original in zip(projected_transcript, transcript)):
        return projected_entry
    if projected_entry is entry:
        projected_entry = propagate_runtime_owned_session_compaction_summary_provenance(
            entry,
            clone_json_value(entry),
        )
    projected_metadata = dict(projected_entry.get(metadata_key) or {})
    projected_metadata["canonical_turn_transcript"] = projected_transcript
    projected_entry[metadata_key] = projected_metadata
    return projected_entry


def _project_filesystem_mutation_history_for_model(
    history_payload: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    projected = [
        _project_model_visible_tool_row(entry) if isinstance(entry, dict) else entry
        for entry in history_payload
    ]
    return history_payload if all(item is original for item, original in zip(projected, history_payload)) else projected


def build_model_visible_history_payload(
    durable_history_payload: list[dict[str, Any]],
    *,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Project durable history into model-visible history payload.

    Owner rule:
    - input: durable/raw history rows (typically repository output + journal recovery)
    - output: model-visible history rows after compaction projection
    - repository remains raw-history owner; model-facing callers use this helper instead of
      re-implementing projector + turn-aware-limit chains ad hoc.
    """
    from kait_os_main.core.common.history_compaction import project_history_for_model
    from kait_os_main.core.common.session_history_read_model import (
        apply_turn_aware_history_limit,
        exclude_synthetic_schedule_trigger_wakes_from_model_history,
        repair_interleaved_execution_history_blocks,
        suppress_interrupted_background_replay_for_model,
    )

    history_payload = project_history_for_model(durable_history_payload)
    history_payload = exclude_synthetic_schedule_trigger_wakes_from_model_history(history_payload)
    history_payload = repair_interleaved_execution_history_blocks(history_payload)
    history_payload = suppress_interrupted_background_replay_for_model(history_payload)
    if isinstance(limit, int) and limit > 0 and len(history_payload) > limit:
        history_payload = apply_turn_aware_history_limit(history_payload, limit)
    return _project_filesystem_mutation_history_for_model(history_payload)


def history_payload_has_completed_compaction_boundary(history_payload: list[dict[str, Any]]) -> bool:
    return has_completed_session_compaction_boundary(history_payload)


def convert_history_payload_to_messages(history_payload: list[dict[str, Any]]) -> tuple[list[Message], bool]:
    converted: list[Message] = []
    has_multimodal = False

    for idx, entry in enumerate(history_payload):
        if not isinstance(entry, dict):
            logger.debug(
                "[SessionCompactionContext] Skipping non-dict history entry at %s: %s",
                idx,
                type(entry).__name__,
            )
            continue

        role = entry.get("role")
        if role not in _SUPPORTED_HISTORY_ROLES:
            logger.debug(
                "[SessionCompactionContext] Unsupported role '%s' in history entry %s",
                role,
                idx,
            )
            continue

        try:
            message = _build_message_from_history_entry(entry)
        except Exception as exc:
            logger.warning(
                "[SessionCompactionContext] Failed to convert history entry %s: %s",
                idx,
                exc,
            )
            continue

        if not has_multimodal:
            has_multimodal = any(
                isinstance(part, dict) and part.get("type") != ContentPartType.TEXT.value
                for part in message.content
            )
        converted.append(message)

    return converted, has_multimodal


def convert_history_payload_to_message_payload(
    history_payload: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    messages, has_multimodal = convert_history_payload_to_messages(history_payload)
    return [message.to_dict() for message in messages], has_multimodal


__all__ = [
    "build_model_visible_history_payload",
    "convert_history_payload_to_message_payload",
    "convert_history_payload_to_messages",
    "extract_history_messages_from_context",
    "history_payload_has_completed_compaction_boundary",
    "resolve_canonical_model_history_limit",
]
