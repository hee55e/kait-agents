"""Tool result message append helpers."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.content import ensure_ucf
from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.enums import ContentPartType

from kait_os_main.core.common.tool_content_authority import mark_model_projection_tool_content
from kait_os_main.core.common.tool_result_normalizer import (
    materialize_tool_result_content,
    tool_result_content_requires_materialization,
)
from kait_os_main.schemas.message import Message

_TEXT_PART_TYPE = ContentPartType.TEXT.value


def _is_content_parts_list(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    return any(isinstance(item, dict) and isinstance(item.get("type"), str) for item in value)


def _extract_embedded_tool_content(content: Any) -> Any:
    """
    Lift nested multimodal parts from structured tool payloads.
    """
    return materialize_tool_result_content(content)


def _normalize_tool_message_content(content: Any) -> Any:
    normalized_input = _extract_embedded_tool_content(content)

    if normalized_input is None:
        return ""

    if isinstance(normalized_input, str):
        return normalized_input

    # Preserve genuine multimodal content-parts list.
    if _is_content_parts_list(normalized_input):
        normalized_parts = ensure_ucf(normalized_input)
        return normalized_parts if isinstance(normalized_parts, list) else normalized_parts

    # Preserve structured tool payloads as-is.
    if isinstance(normalized_input, (dict, list, int, float, bool)):
        return normalized_input

    if isinstance(normalized_input, (bytes, bytearray, memoryview)):
        return bytes(normalized_input).decode("utf-8", errors="replace")

    raise TypeError(
        f"Unsupported tool result payload type: {type(normalized_input).__name__}. "
        "Automatic string serialization is disabled."
    )


def _has_structured_error_contract(payload: dict[str, Any]) -> bool:
    """Return true when a dict already carries a canonical tool failure contract."""
    if payload.get("success") is False:
        return True
    if payload.get("error_code") not in (None, ""):
        return True
    if payload.get("error_message") not in (None, ""):
        return True
    if isinstance(payload.get("error"), dict):
        return True
    status = str(payload.get("status") or "").strip().lower()
    if status in {"error", "failed", "failure", "timeout", "timed_out", "cancelled", "canceled"}:
        return True
    exit_code = payload.get("exit_code")
    return isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0


def _error_text_already_prefixed(text: str, *, content_already_projected: bool = False) -> bool:
    stripped = text.lstrip()
    if stripped.startswith("Error:"):
        return True
    if not content_already_projected:
        return False
    first_line = stripped.splitlines()[0] if stripped else ""
    return first_line.startswith("ERR ")


def _apply_error_prefix(content: Any, *, content_already_projected: bool = False) -> Any:
    if isinstance(content, str):
        if _error_text_already_prefixed(
            content,
            content_already_projected=content_already_projected,
        ):
            return content
        return f"Error: {content}"

    if isinstance(content, list):
        if content and isinstance(content[0], dict) and content[0].get("type") == _TEXT_PART_TYPE:
            first_part = dict(content[0])
            first_text = str(first_part.get("text", ""))
            if _error_text_already_prefixed(
                first_text,
                content_already_projected=content_already_projected,
            ):
                return content
            first_part["text"] = f"Error: {first_text}"
            return [first_part, *content[1:]]

        if _is_content_parts_list(content):
            return [{"type": _TEXT_PART_TYPE, "text": "Error: "}, *content]

        return {"error": True, "result": content}

    if isinstance(content, dict):
        payload = dict(content)
        if not _has_structured_error_contract(payload):
            payload.setdefault("error", True)
        return payload

    return {"error": True, "result": content}


def stamp_next_recursion_occurrence_index(
    messages: list[Message],
    metadata: dict[str, Any],
    occurrence_group: str | None,
) -> None:
    """Stamp the next contiguous local row index for one recursion occurrence."""
    normalized_group = str(occurrence_group or "").strip()
    if not normalized_group:
        return

    metadata["recursion_occurrence_group"] = normalized_group
    existing_indexes: set[int] = set()
    group_row_count = 0
    for message in messages:
        message_metadata = getattr(message, "metadata", None)
        if not isinstance(message_metadata, dict):
            continue
        if str(message_metadata.get("recursion_occurrence_group") or "").strip() != normalized_group:
            continue
        group_row_count += 1
        occurrence_index = message_metadata.get("recursion_occurrence_index")
        if (
            not isinstance(occurrence_index, int)
            or isinstance(occurrence_index, bool)
            or occurrence_index < 0
            or occurrence_index in existing_indexes
        ):
            return
        existing_indexes.add(occurrence_index)

    if group_row_count == 0 or existing_indexes != set(range(group_row_count)):
        return
    metadata["recursion_occurrence_index"] = group_row_count


def add_tool_result_to_messages(
    messages: list[Message],
    tool_results_batch: list[dict[str, Any]],
    tool_call_id: str,
    content: Any,
    tool_name: str | None,
    provider: str,
    is_error: bool = False,
    metadata: dict[str, Any] | None = None,
    content_already_projected: bool = False,
    occurrence_group: str | None = None,
) -> None:
    """Append one recursion-owned, model-facing tool-result occurrence.

    Every message produced here is the sole model-history content projection for
    that occurrence. Raw/full execution evidence remains in tool lifecycle and
    journal facts; ``content_already_projected`` only controls normalization.
    """
    _ = tool_results_batch
    _ = provider

    if content_already_projected and _is_content_parts_list(content):
        normalized_parts = ensure_ucf(content)
        normalized_content = normalized_parts if isinstance(normalized_parts, list) else normalized_parts
    elif (
        content_already_projected
        and not isinstance(content, list)
        and not tool_result_content_requires_materialization(content)
    ):
        normalized_content = "" if content is None else content
    else:
        normalized_content = _normalize_tool_message_content(content)
    normalized_metadata = dict(metadata or {}) if isinstance(metadata, dict) else {}
    stamp_next_recursion_occurrence_index(
        messages,
        normalized_metadata,
        occurrence_group,
    )

    normalized_metadata = mark_model_projection_tool_content(normalized_metadata)

    if is_error:
        normalized_content = _apply_error_prefix(
            normalized_content,
            content_already_projected=content_already_projected,
        )
        if "error" not in normalized_metadata:
            normalized_metadata["error"] = normalize_error_payload(content)
        normalized_metadata.setdefault("is_error_fallback", True)

    messages.append(
        Message.tool(
            content=normalized_content,
            tool_call_id=tool_call_id,
            name=tool_name,
            metadata=normalized_metadata or None,
            is_error=is_error,
        )
    )


def finalize_batched_tool_results(
    messages: list[Message],
    tool_results_batch: list[dict[str, Any]],
    provider: str,
) -> None:
    """배치 처리 호환용 no-op 함수 (공개 시그니처 유지)."""
    _ = messages
    _ = tool_results_batch
    _ = provider


__all__ = [
    "add_tool_result_to_messages",
    "finalize_batched_tool_results",
    "stamp_next_recursion_occurrence_index",
]
