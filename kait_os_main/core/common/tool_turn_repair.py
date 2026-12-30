"""Tool-turn repair helpers.

Runtime invariant: a model-visible assistant tool call must always be followed by a
model-visible tool result. Missing/malformed/backend-failed tool results are
represented as synthetic *error tool results* instead of interrupting recursion.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

_SYNTHETIC_TOOL_NAME = "kait_tool_result_repair"

# A synthetic closure proves only that no durable result exists. It must not read
# as "the tool ran and failed": the call may have been dispatched and lost.
OUTCOME_UNKNOWN_NOTICE = (
    "The call may have started before the interruption and its outcome is unknown, "
    "not a confirmed failure. Verify the actual state before repeating it."
)
# The restart capsule recorded a durable intent row for this call, so dispatch is
# proven and only the outcome is missing.
DISPATCHED_OUTCOME_UNKNOWN_NOTICE = (
    "This call was journaled as started before the interruption, so its outcome is unknown, "
    "not a confirmed failure. Verify the actual state before repeating it."
)
# No durable evidence shows the call started; recovery did not replay it.
NOT_CONFIRMED_DISPATCH_NOTICE = (
    "No durable evidence shows this call started before the interruption, and recovery did not replay it. "
    "Verify the actual state before repeating it."
)
_OUTCOME_UNKNOWN_NOTICES = (
    OUTCOME_UNKNOWN_NOTICE,
    DISPATCHED_OUTCOME_UNKNOWN_NOTICE,
    NOT_CONFIRMED_DISPATCH_NOTICE,
)

ToolCallSignature = tuple[str, str, str]


def normalize_tool_turn_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text[5:] if text.startswith("call_") else text


def tool_call_semantic_signature(tool_call: object) -> ToolCallSignature | None:
    """Return (exact id, name, canonical arguments) for one tool call, or None when it has no identity."""
    if not isinstance(tool_call, dict):
        return None
    exact_id = str(
        tool_call.get("id")
        or tool_call.get("tool_call_id")
        or tool_call.get("tool_use_id")
        or ""
    ).strip()
    function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
    name = str(function_payload.get("name") or tool_call.get("name") or "").strip()
    raw_arguments = (
        function_payload.get("arguments")
        if "arguments" in function_payload
        else tool_call.get("arguments", tool_call.get("args", tool_call.get("input")))
    )
    if not exact_id or not name:
        return None
    parsed_arguments = raw_arguments
    if isinstance(raw_arguments, str):
        try:
            parsed_arguments = json.loads(raw_arguments)
        except (TypeError, ValueError):
            parsed_arguments = raw_arguments
    try:
        canonical_arguments = json.dumps(
            parsed_arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        canonical_arguments = repr(parsed_arguments)
    return exact_id, name, canonical_arguments


def resolve_tool_call_name(tool_call: dict[str, Any] | None) -> str:
    if not isinstance(tool_call, dict):
        return "unknown"
    function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
    name = tool_call.get("name") or function_payload.get("name") or tool_call.get("tool_name")
    normalized = str(name or "").strip()
    return normalized or "unknown"


def resolve_tool_call_id(tool_call: dict[str, Any] | None, *, fallback_index: int = 0) -> str:
    if isinstance(tool_call, dict):
        tool_call_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
        normalized = str(tool_call_id or "").strip()
        if normalized:
            return normalized
    return f"synthetic_missing_tool_call_id_{fallback_index}"


def build_synthetic_tool_error_payload(
    *,
    reason: str,
    tool_call_id: str,
    tool_name: str | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
    outcome_unknown: bool = True,
    dispatch_state: str = "unknown",
) -> dict[str, Any]:
    tool_name = str(tool_name or "unknown").strip() or "unknown"
    reason = str(reason or "tool_result_repaired").strip() or "tool_result_repaired"
    base_message = str(
        message or "KAIT repaired a missing or malformed tool result so recursion can continue."
    ).strip()
    normalized_dispatch_state = str(dispatch_state or "unknown").strip().lower() or "unknown"
    notice = OUTCOME_UNKNOWN_NOTICE
    if normalized_dispatch_state == "dispatched":
        notice = DISPATCHED_OUTCOME_UNKNOWN_NOTICE
    elif normalized_dispatch_state == "not_confirmed":
        notice = NOT_CONFIRMED_DISPATCH_NOTICE
    if outcome_unknown and not any(existing in base_message for existing in _OUTCOME_UNKNOWN_NOTICES):
        message = f"{base_message} {notice}"
    else:
        message = base_message
    payload_details = clone_json_value(details) if isinstance(details, dict) else {}
    payload_details.update(
        {
            "reason": reason,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
        }
    )
    if outcome_unknown:
        payload_details["dispatch_state"] = normalized_dispatch_state
    error_payload = normalize_error_payload(
        {"message": message, "details": payload_details},
        default_code=reason,
    )
    payload: dict[str, Any] = {
        "ok": False,
        "success": False,
        "is_error": True,
        "synthetic": True,
        "source": "kait_tool_turn_repair",
        "reason": reason,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "error": error_payload,
        "message": error_payload.get("message") or message,
        "details": payload_details,
    }
    if outcome_unknown:
        payload.update(
            {
                "status": "outcome_unknown",
                "outcome_unknown": True,
                "dispatch_state": normalized_dispatch_state,
            }
        )
    return payload


def build_synthetic_tool_error_metadata(
    *,
    reason: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    error_payload = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error_payload, dict):
        error_payload = normalize_error_payload(payload, default_code=reason)
    metadata: dict[str, Any] = {
        "error": clone_json_value(error_payload),
        "error_code": str(error_payload.get("code") or reason),
        "is_error_fallback": True,
        "synthetic_tool_result": True,
        "tool_result_repair_reason": reason,
    }
    if isinstance(payload, dict) and payload.get("outcome_unknown") is True:
        metadata["outcome_unknown"] = True
        metadata["dispatch_state"] = str(payload.get("dispatch_state") or "unknown")
    return metadata



def build_synthetic_tool_call(
    *,
    tool_call_id: str,
    tool_name: str | None = None,
    arguments: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    tool_name = str(tool_name or _SYNTHETIC_TOOL_NAME).strip() or _SYNTHETIC_TOOL_NAME
    if isinstance(arguments, str):
        arguments_text = arguments
    else:
        arguments_text = json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)
    return {
        "id": tool_call_id,
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": arguments_text,
        },
    }




def _tool_calls_from_assistant_row(row: dict[str, Any]) -> list[dict[str, Any]]:
    tool_calls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    raw_tool_calls = row.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = resolve_tool_call_id(tool_call, fallback_index=len(tool_calls))
            if normalize_tool_turn_id(tool_call_id) in seen_ids:
                continue
            seen_ids.add(normalize_tool_turn_id(tool_call_id))
            tool_calls.append({**clone_json_value(tool_call), "id": tool_call_id})
    content = row.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = str(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id") or "").strip()
            if not tool_call_id:
                tool_call_id = f"synthetic_content_tool_use_id_{len(tool_calls)}"
            normalized_id = normalize_tool_turn_id(tool_call_id)
            if normalized_id in seen_ids:
                continue
            seen_ids.add(normalized_id)
            tool_calls.append(
                {
                    "id": tool_call_id,
                    "type": "function",
                    "function": {
                        "name": str(part.get("name") or "unknown").strip() or "unknown",
                        "arguments": json.dumps(part.get("input") or {}, ensure_ascii=False, sort_keys=True),
                    },
                }
            )
    return tool_calls


def _synthetic_tool_row_for_pending(
    pending: dict[str, Any],
    *,
    reason: str,
    boundary: str,
) -> dict[str, Any]:
    tool_call_id = str(pending.get("id") or "").strip() or "synthetic_missing_tool_call_id"
    tool_name = str(pending.get("name") or "unknown").strip() or "unknown"
    payload = build_synthetic_tool_error_payload(
        reason=reason,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        message=(
            "The canonical turn transcript had an assistant tool call without a matching tool result "
            f"before {boundary}. KAIT inserted this synthetic error tool result to preserve ordered tool-turn closure."
        ),
        details={"boundary": boundary},
    )
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "name": tool_name,
        "content": payload,
        "metadata": build_synthetic_tool_error_metadata(reason=reason, payload=payload),
    }


def _synthetic_assistant_row_for_orphan_tool(row: dict[str, Any], *, reason: str) -> dict[str, Any]:
    tool_call_id, tool_name = _resolve_orphan_tool_identity(row)
    return {
        "role": "assistant",
        "content": [],
        "tool_calls": [build_synthetic_tool_call(tool_call_id=tool_call_id, tool_name=tool_name)],
        "metadata": {
            "synthetic_tool_call_repair": True,
            "tool_result_repair_reason": reason,
        },
    }


def _resolve_orphan_tool_identity(row: dict[str, Any]) -> tuple[str, str]:
    tool_call_id = str(row.get("tool_call_id") or row.get("tool_use_id") or "").strip()
    if not tool_call_id:
        tool_call_id = "synthetic_orphan_tool_call_id"
        row["tool_call_id"] = tool_call_id
    tool_name = str(row.get("name") or row.get("tool_name") or _SYNTHETIC_TOOL_NAME).strip() or _SYNTHETIC_TOOL_NAME
    return tool_call_id, tool_name


def _try_attach_orphan_tool_anchor_to_previous_assistant(
    repaired: list[dict[str, Any]],
    row: dict[str, Any],
    *,
    reason: str,
) -> bool:
    """Preserve existing assistant->tool row order when repairing persistence/history rows.

    If an orphan tool result immediately follows an assistant row, inserting a new
    synthetic assistant row would shift existing DB projection indexes. Attaching
    the synthetic tool_call to the previous assistant keeps the transcript
    provider-valid while preserving append-only row reconciliation.
    """
    if not repaired:
        return False
    previous = repaired[-1]
    if not isinstance(previous, dict) or str(previous.get("role") or "").strip().lower() != "assistant":
        return False

    tool_call_id, tool_name = _resolve_orphan_tool_identity(row)
    normalized_tool_call_id = normalize_tool_turn_id(tool_call_id)
    raw_tool_calls = previous.get("tool_calls")
    tool_calls = clone_json_value(raw_tool_calls) if isinstance(raw_tool_calls, list) else []
    if any(
        normalize_tool_turn_id(resolve_tool_call_id(tool_call, fallback_index=idx)) == normalized_tool_call_id
        for idx, tool_call in enumerate(tool_calls)
        if isinstance(tool_call, dict)
    ):
        return False

    tool_calls.append(build_synthetic_tool_call(tool_call_id=tool_call_id, tool_name=tool_name))
    previous["tool_calls"] = tool_calls
    metadata = clone_json_value(previous.get("metadata")) if isinstance(previous.get("metadata"), dict) else {}
    metadata.update(
        {
            "synthetic_tool_call_repair": True,
            "tool_result_repair_reason": reason,
            "orphan_tool_anchor_attached_to_previous_assistant": True,
        }
    )
    previous["metadata"] = metadata
    return True


def repair_canonical_tool_turn_transcript(
    canonical_turn_transcript: list[dict[str, Any]],
    *,
    reason: str = "canonical_tool_turn_repaired",
) -> list[dict[str, Any]]:
    """Return a provider-valid assistant/tool transcript by inserting repair rows.

    The function never drops assistant/tool facts. It closes missing assistant
    tool results with synthetic error tool rows and anchors orphan tool rows by
    inserting a synthetic assistant tool_call immediately before the orphan.
    """
    repaired: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def close_pending(boundary: str) -> None:
        if not pending:
            return
        for item in list(pending):
            repaired.append(_synthetic_tool_row_for_pending(item, reason=reason, boundary=boundary))
        pending.clear()

    for raw_row in canonical_turn_transcript or []:
        if not isinstance(raw_row, dict):
            continue
        row = clone_json_value(raw_row)
        role = str(row.get("role") or "").strip().lower()
        if role == "assistant":
            close_pending("next assistant row")
            repaired.append(row)
            for tool_call in _tool_calls_from_assistant_row(row):
                pending.append(
                    {
                        "id": resolve_tool_call_id(tool_call, fallback_index=len(pending)),
                        "name": resolve_tool_call_name(tool_call),
                    }
                )
            continue
        if role != "tool":
            close_pending(f"unsupported role {role or 'unknown'}")
            repaired.append(row)
            continue

        tool_call_id = str(row.get("tool_call_id") or row.get("tool_use_id") or "").strip()
        tool_name = str(row.get("name") or row.get("tool_name") or "").strip()
        matched_index: int | None = None
        match_source: str | None = None

        if tool_call_id:
            for idx, item in enumerate(pending):
                if str(item.get("id") or "").strip() == tool_call_id:
                    matched_index = idx
                    match_source = "canonical_tool_id_exact_match"
                    break

        if matched_index is None and tool_call_id:
            normalized_tool_call_id = normalize_tool_turn_id(tool_call_id)
            normalized_matches = [
                (idx, item)
                for idx, item in enumerate(pending)
                if normalize_tool_turn_id(item.get("id")) == normalized_tool_call_id
            ]
            if len(normalized_matches) == 1:
                matched_index = normalized_matches[0][0]
                match_source = "canonical_tool_id_normalized_match"
            elif len(normalized_matches) > 1 and tool_name:
                named_matches = [
                    (idx, item)
                    for idx, item in normalized_matches
                    if str(item.get("name") or "").strip() == tool_name
                ]
                if len(named_matches) == 1:
                    matched_index = named_matches[0][0]
                    match_source = "canonical_tool_id_normalized_name_match"

        if matched_index is None and tool_name:
            named_matches = [
                (idx, item)
                for idx, item in enumerate(pending)
                if str(item.get("name") or "").strip() == tool_name
            ]
            if len(named_matches) == 1:
                matched_index = named_matches[0][0]
                match_source = "canonical_tool_name_match"

        if matched_index is not None:
            matched = pending.pop(matched_index)
            expected_id = str(matched.get("id") or "").strip()
            if expected_id and tool_call_id != expected_id:
                row["tool_call_id"] = expected_id
                metadata = clone_json_value(row.get("metadata")) if isinstance(row.get("metadata"), dict) else {}
                metadata.update(
                    {
                        "tool_call_id_repaired": True,
                        "original_tool_call_id": tool_call_id or None,
                        "tool_call_id_recovery_source": match_source or "canonical_tool_turn_match",
                    }
                )
                row["metadata"] = metadata
            repaired.append(row)
            continue

        close_pending("orphan tool row")
        if not _try_attach_orphan_tool_anchor_to_previous_assistant(repaired, row, reason=reason):
            repaired.append(_synthetic_assistant_row_for_orphan_tool(row, reason=reason))
        repaired.append(row)

    close_pending("end of transcript")
    return repaired


__all__ = [
    "ToolCallSignature",
    "build_synthetic_tool_call",
    "build_synthetic_tool_error_metadata",
    "build_synthetic_tool_error_payload",
    "repair_canonical_tool_turn_transcript",
    "normalize_tool_turn_id",
    "resolve_tool_call_id",
    "resolve_tool_call_name",
    "tool_call_semantic_signature",
]
