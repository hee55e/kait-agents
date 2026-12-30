"""Pure tool-occurrence extraction and settlement classification."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.tool_turn_repair import (
    ToolCallSignature,
    tool_call_semantic_signature,
)


_ASSISTANT_TOOL_CALL_TYPES = frozenset({"function", "tool_call"})
_ASSISTANT_REJECTED_TOOL_CONTENT_TYPES = frozenset(
    {
        "function_call",
        "function_call_output",
        "native_tool_call",
        "native_tool_result",
        "native_tool_update",
        "tool_call",
        "tool_output",
        "tool_result",
    }
)

ToolOccurrence = tuple[str, str | None, str | None, str | None]


def surface_value(surface: Any, key: str) -> Any:
    if isinstance(surface, dict):
        return surface.get(key)
    return getattr(surface, key, None)


def assistant_tool_call_occurrence_signatures(
    surface: Any,
) -> tuple[bool, list[ToolCallSignature | None]]:
    raw_tool_calls = surface_value(surface, "tool_calls")
    tool_call_occurrences: list[ToolCallSignature | None] = []
    tool_calls_observed = isinstance(raw_tool_calls, list) and bool(raw_tool_calls)
    tool_calls_invalid = raw_tool_calls is not None and not isinstance(raw_tool_calls, list)
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                tool_calls_invalid = True
                continue
            if "type" in tool_call:
                raw_type = tool_call.get("type")
                normalized_type = raw_type.strip().lower() if isinstance(raw_type, str) else None
                if normalized_type not in _ASSISTANT_TOOL_CALL_TYPES:
                    tool_calls_invalid = True
                    continue
            signature = tool_call_semantic_signature(tool_call)
            if signature is None:
                tool_calls_invalid = True
            tool_call_occurrences.append(signature)

    content = surface_value(surface, "content")
    content_tool_call_occurrences: list[ToolCallSignature | None] = []
    content_observed = False
    content_invalid = False
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            raw_type = part.get("type")
            normalized_type = raw_type.strip().lower() if isinstance(raw_type, str) else None
            if normalized_type == "tool_use":
                content_observed = True
                signature = tool_call_semantic_signature(part)
                if signature is None:
                    content_invalid = True
                content_tool_call_occurrences.append(signature)
                continue

            call_shaped = bool(
                any(key in part for key in ("tool_call_id", "tool_use_id"))
                or (
                    "name" in part
                    and any(key in part for key in ("input", "arguments", "args"))
                )
            )
            if normalized_type in _ASSISTANT_REJECTED_TOOL_CONTENT_TYPES or call_shaped:
                content_observed = True
                content_invalid = True

    if tool_calls_invalid or content_invalid:
        return True, [None]
    if tool_calls_observed and content_observed:
        if tool_call_occurrences != content_tool_call_occurrences:
            return True, [None]
        return True, tool_call_occurrences
    if tool_calls_observed:
        return True, tool_call_occurrences
    return content_observed, content_tool_call_occurrences


def assistant_tool_call_occurrence_ids(surface: Any) -> tuple[bool, list[str | None]]:
    observed, signatures = assistant_tool_call_occurrence_signatures(surface)
    return observed, [signature[0] if signature is not None else None for signature in signatures]


def tool_result_occurrence_id(surface: Any) -> str | None:
    for key in ("tool_call_id", "tool_use_id"):
        candidate = str(surface_value(surface, key) or "").strip()
        if candidate:
            return candidate
    return None


def tool_occurrence_sequence(surfaces: list[Any]) -> tuple[bool, list[ToolOccurrence]]:
    observed = False
    occurrences: list[ToolOccurrence] = []
    for surface in surfaces:
        role = str(surface_value(surface, "role") or "").strip().lower()
        if role == "assistant":
            assistant_observed, signatures = assistant_tool_call_occurrence_signatures(surface)
            if assistant_observed:
                observed = True
                occurrences.extend(
                    (
                        "call",
                        signature[0] if signature is not None else None,
                        signature[1] if signature is not None else None,
                        signature[2] if signature is not None else None,
                    )
                    for signature in signatures
                )
        elif role == "tool":
            observed = True
            occurrences.append(("result", tool_result_occurrence_id(surface), None, None))
    return observed, occurrences


def tool_occurrences_are_fully_settled(occurrences: list[ToolOccurrence]) -> bool:
    pending_counts: dict[str, int] = {}
    call_count = 0
    result_count = 0
    for occurrence_type, occurrence_call_id, _tool_name, _arguments_signature in occurrences:
        if not occurrence_call_id:
            return False
        if occurrence_type == "call":
            call_count += 1
            pending_counts[occurrence_call_id] = pending_counts.get(occurrence_call_id, 0) + 1
            continue

        result_count += 1
        pending_count = pending_counts.get(occurrence_call_id, 0)
        if pending_count <= 0:
            return False
        if pending_count == 1:
            pending_counts.pop(occurrence_call_id, None)
        else:
            pending_counts[occurrence_call_id] = pending_count - 1

    return call_count > 0 and result_count == call_count and not pending_counts



def _settled_assistant_call_signatures(
    surfaces: list[Any],
) -> tuple[bool, list[ToolCallSignature]]:
    observed, occurrences = tool_occurrence_sequence(surfaces)
    if not observed or not tool_occurrences_are_fully_settled(occurrences):
        return observed, []
    signatures: list[ToolCallSignature] = []
    for occurrence_type, call_id, tool_name, arguments_signature in occurrences:
        if occurrence_type != "call":
            continue
        if not call_id or not tool_name or arguments_signature is None:
            return True, []
        signatures.append((call_id, tool_name, arguments_signature))
    return True, signatures


def assistant_tool_projection_matches_settled_history(
    current_surface: Any,
    historical_surfaces: list[Any],
    *,
    canonical_surfaces: list[Any] | None = None,
) -> bool:
    """Return true only for an exact projection of already-settled tool calls.

    Current assistant syntax is not executable authority by itself.  A historical
    projection must preserve call id, tool name, canonical arguments, order, and
    multiplicity, while every historical occurrence is closed by a later result.
    When a second canonical surface carries tool occurrences it must agree exactly
    with the message-history surface instead of becoming a competing truth.
    """

    current_observed, current_signatures = assistant_tool_call_occurrence_signatures(
        current_surface
    )
    if (
        not current_observed
        or not current_signatures
        or any(signature is None for signature in current_signatures)
    ):
        return False
    exact_current = [
        signature for signature in current_signatures if signature is not None
    ]

    historical_observed, historical_signatures = _settled_assistant_call_signatures(
        historical_surfaces
    )
    if (
        not historical_observed
        or not historical_signatures
        or historical_signatures != exact_current
    ):
        return False

    if canonical_surfaces:
        canonical_observed, canonical_signatures = _settled_assistant_call_signatures(
            canonical_surfaces
        )
        if canonical_observed and canonical_signatures != historical_signatures:
            return False
    return True
