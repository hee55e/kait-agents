import logging
from collections import Counter
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.observability import emit_execution_trace

from kait_os_main.core.common.tool_content_authority import mark_model_projection_tool_content
from kait_os_main.core.common.tool_turn_repair import (
    build_synthetic_tool_call,
    build_synthetic_tool_error_metadata,
    build_synthetic_tool_error_payload,
    normalize_tool_turn_id,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)
_ORPHAN_REPAIR_LOG_COUNTS: Counter[str] = Counter()
_ORPHAN_REPAIR_WARNING_LIMIT_PER_TOOL = 3
_ORPHAN_REPAIR_WARNING_BULK_INTERVAL = 25


class ModelVisibleToolTurnInvariantError(RuntimeError):
    """Provider/terminal history contains an unproven tool occurrence."""

    def __init__(self, issues: list[dict[str, Any]], *, boundary: str) -> None:
        self.issues = clone_json_value(issues)
        self.boundary = str(boundary or "unknown")
        super().__init__(
            "model_visible_tool_turn_invariant_failed: "
            f"boundary={self.boundary} issues={self.issues}"
        )


def _tool_call_ids_from_assistant_message(message: Message) -> list[str]:
    tool_call_ids: list[str] = []
    seen: set[str] = set()

    explicit_tool_calls = getattr(message, "tool_calls", None)
    if isinstance(explicit_tool_calls, list):
        for tool_call in explicit_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = normalize_tool_turn_id(
                tool_call.get("id")
                or tool_call.get("tool_use_id")
                or tool_call.get("tool_call_id")
            )
            if tool_call_id and tool_call_id not in seen:
                seen.add(tool_call_id)
                tool_call_ids.append(tool_call_id)

    content = getattr(message, "content", None)
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = normalize_tool_turn_id(
                part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
            )
            if tool_call_id and tool_call_id not in seen:
                seen.add(tool_call_id)
                tool_call_ids.append(tool_call_id)
    return tool_call_ids


def _tool_result_ids_from_message(message: Message) -> list[str]:
    role = str(getattr(message, "role", "") or "").strip().lower()
    if role == "tool":
        tool_call_id = normalize_tool_turn_id(getattr(message, "tool_call_id", None))
        return [tool_call_id] if tool_call_id else []
    if role != "user":
        return []

    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return []
    result_ids: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_result":
            continue
        tool_call_id = normalize_tool_turn_id(
            part.get("tool_use_id") or part.get("tool_call_id") or part.get("id")
        )
        if tool_call_id:
            result_ids.append(tool_call_id)
    return result_ids


def validate_model_visible_tool_turns(
    messages: list[Message],
    *,
    boundary: str,
) -> None:
    """Require exactly one real model-visible result for every assistant tool call.

    This is intentionally stricter than ``sanitize_message_history``. Sanitization
    remains a compatibility/recovery surface, while provider re-entry and terminal
    finalization must not convert an unresolved live occurrence into normal history.
    """

    pending: list[tuple[str, int]] = []
    issues: list[dict[str, Any]] = []

    def close_pending(*, message_index: int | None, reason: str) -> None:
        for tool_call_id, assistant_index in pending:
            issues.append(
                {
                    "reason": reason,
                    "tool_call_id": tool_call_id,
                    "assistant_index": assistant_index,
                    "boundary_index": message_index,
                }
            )
        pending.clear()

    for message_index, message in enumerate(messages):
        role = str(getattr(message, "role", "") or "").strip().lower()
        metadata = getattr(message, "metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        result_ids = _tool_result_ids_from_message(message)

        if result_ids:
            if metadata.get("synthetic_tool_result") is True or str(
                metadata.get("tool_result_repair_reason") or ""
            ).strip():
                issues.append(
                    {
                        "reason": "synthetic_tool_result_not_durable_evidence",
                        "tool_call_ids": result_ids,
                        "message_index": message_index,
                    }
                )
            for tool_call_id in result_ids:
                matching_indexes = [
                    index
                    for index, (pending_id, _assistant_index) in enumerate(pending)
                    if pending_id == tool_call_id
                ]
                if not matching_indexes:
                    # Background/native completion facts may be introduced as a
                    # standalone tool row and receive their protocol anchor in the
                    # provider projection. The fail-closed invariant here is the
                    # opposite direction: never allow an assistant request to lose
                    # its real result.
                    continue
                if len(matching_indexes) != 1:
                    issues.append(
                        {
                            "reason": "ambiguous_tool_result",
                            "tool_call_id": tool_call_id,
                            "message_index": message_index,
                        }
                    )
                    continue
                pending.pop(matching_indexes[0])

            residual_user_content = role == "user" and any(
                not isinstance(part, dict)
                or str(part.get("type") or "").strip().lower() != "tool_result"
                for part in (getattr(message, "content", None) or [])
            )
            if residual_user_content and pending:
                close_pending(
                    message_index=message_index,
                    reason="missing_tool_result_before_boundary",
                )
            continue

        if pending:
            close_pending(
                message_index=message_index,
                reason="missing_tool_result_before_boundary",
            )

        if role != "assistant":
            continue
        if metadata.get("synthetic_tool_call_repair") is True:
            issues.append(
                {
                    "reason": "synthetic_tool_call_not_durable_evidence",
                    "message_index": message_index,
                }
            )
        tool_call_ids = _tool_call_ids_from_assistant_message(message)
        if len(tool_call_ids) != len(set(tool_call_ids)):
            issues.append(
                {
                    "reason": "duplicate_assistant_tool_call_id",
                    "message_index": message_index,
                }
            )
        pending.extend((tool_call_id, message_index) for tool_call_id in tool_call_ids)

    if pending:
        close_pending(message_index=None, reason="missing_tool_result_at_end_of_history")
    if issues:
        raise ModelVisibleToolTurnInvariantError(issues, boundary=boundary)


def _normalize_metadata_text(value: Any) -> str:
    return str(value or "").strip()


def _infer_tool_name_from_mapping(payload: Any) -> tuple[str | None, str | None]:
    if not isinstance(payload, dict):
        return None, None
    for key in (
        "name",
        "tool_name",
        "original_name",
        "lookup_name",
        "display_name",
        "function_name",
        "utcp_tool_name",
    ):
        value = _normalize_metadata_text(payload.get(key))
        if value:
            return value, key
    function_payload = payload.get("function")
    if isinstance(function_payload, dict):
        value = _normalize_metadata_text(function_payload.get("name"))
        if value:
            return value, "function.name"
    for nested_key in ("tool", "tool_call", "tool_use", "metadata", "data"):
        nested_value, nested_source = _infer_tool_name_from_mapping(payload.get(nested_key))
        if nested_value:
            return nested_value, f"{nested_key}.{nested_source}"
    return None, None


def _infer_tool_name_from_message(tool_message: Message) -> tuple[str, str]:
    explicit_name = _normalize_metadata_text(getattr(tool_message, "name", None))
    if explicit_name:
        return explicit_name, "message.name"

    metadata = getattr(tool_message, "metadata", None)
    inferred, source = _infer_tool_name_from_mapping(metadata)
    if inferred:
        return inferred, f"metadata.{source}"

    content = getattr(tool_message, "content", None)
    inferred, source = _infer_tool_name_from_mapping(content)
    if inferred:
        return inferred, f"content.{source}"

    if isinstance(content, list):
        for index, part in enumerate(content):
            inferred, source = _infer_tool_name_from_mapping(part)
            if inferred:
                return inferred, f"content[{index}].{source}"

    return "unknown", "unknown"


def _message_context_identifier(message: Message | None) -> str | None:
    if message is None:
        return None
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    for key in ("execution_id", "request_id", "openai_response_id", "response_id", "session_id"):
        value = _normalize_metadata_text(metadata.get(key))
        if value:
            return f"{key}:{value}"
    return None


def _emit_tool_turn_repair_trace(
    *,
    event: str,
    tool_call_id: str | None,
    tool_name: str | None,
    reason: str,
    severity: str,
    repair_count: int,
    name_source: str | None = None,
    context: dict[str, Any] | None = None,
) -> None:
    fields: dict[str, Any] = {
        "trace_event": "tool_turn_repair",
        "repair_event": event,
        "reason": reason,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "severity": severity,
        "repair_count": repair_count,
        "name_source": name_source,
    }
    if isinstance(context, dict):
        for key in ("execution_id", "request_id", "openai_response_id", "response_id", "session_id", "provider", "model_name", "iteration", "source"):
            value = context.get(key)
            if value is not None:
                fields[key] = value
    emit_execution_trace("recursion.tool_turn_repair", status=severity, **fields)


def _message_has_orphan_tool_result_repair(message: Message) -> bool:
    metadata = getattr(message, "metadata", None)
    return isinstance(metadata, dict) and bool(metadata.get("orphan_tool_result_repaired"))


def get_tool_turn_repair_observability(messages: list[Message]) -> dict[str, Any]:
    """Return compact counters for provider-call repair observability."""
    orphan_messages = [message for message in messages if _message_has_orphan_tool_result_repair(message)]
    return {
        "orphan_tool_result_repaired_count": len(orphan_messages),
        "orphan_tool_result_repaired_tools": [
            str(getattr(message, "name", None) or "unknown").strip() or "unknown"
            for message in orphan_messages
        ],
        "orphan_tool_result_repaired_ids": [
            str(getattr(message, "tool_call_id", None) or "").strip()
            for message in orphan_messages
            if str(getattr(message, "tool_call_id", None) or "").strip()
        ],
    }


def _should_warn_orphan_repair(tool_name: str, repair_count: int) -> bool:
    if repair_count <= _ORPHAN_REPAIR_WARNING_LIMIT_PER_TOOL:
        return True
    return repair_count % _ORPHAN_REPAIR_WARNING_BULK_INTERVAL == 0


def _log_orphan_tool_repair(
    *,
    tool_call_id: str,
    tool_name: str,
    reason: str,
    name_source: str,
    context: dict[str, Any] | None,
) -> None:
    count_key = f"{tool_name}:{reason}"
    _ORPHAN_REPAIR_LOG_COUNTS[count_key] += 1
    repair_count = _ORPHAN_REPAIR_LOG_COUNTS[count_key]
    should_warn = _should_warn_orphan_repair(tool_name, repair_count)
    severity = "warning" if should_warn else "info"
    _emit_tool_turn_repair_trace(
        event="orphan_tool_result_repaired",
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        reason=reason,
        severity=severity,
        repair_count=repair_count,
        name_source=name_source,
        context=context,
    )
    log_method = logger.warning if should_warn else logger.info
    log_method(
        "[RecursionMixin] 🛠️ Sanitization preserved orphan tool result by inserting synthetic assistant tool_call: tool=%s id=%s reason=%s name_source=%s repair_count=%s severity=%s",
        tool_name,
        tool_call_id,
        reason,
        name_source,
        repair_count,
        severity,
    )


def _restart_dispatch_states_from_messages(messages: list[Message]) -> dict[str, str]:
    """Read restart-capsule dispatch evidence for the synthetic closure rows.

    A resume capsule records which tool calls had a durable intent row at the cut
    (``dispatched_tool_barriers``) and which were never confirmed to have started
    (``unresolved_tool_barriers`` / ``unknown_tool_barriers``).  Carrying that
    verdict into the synthetic result lets the model read "started, outcome
    unknown" instead of a plain failure.
    """

    dispatched: set[str] = set()
    unconfirmed: set[str] = set()
    for message in messages:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        capsule = metadata.get("runtime_resume_capsule")
        if not isinstance(capsule, dict):
            continue
        decision = capsule.get("recovery_decision")
        if not isinstance(decision, dict):
            continue
        for key, bucket in (
            ("dispatched_tool_barriers", dispatched),
            ("unresolved_tool_barriers", unconfirmed),
            ("unknown_tool_barriers", unconfirmed),
        ):
            for identity in decision.get(key) or []:
                text = str(identity or "").strip()
                if text.startswith("call:"):
                    normalized = normalize_tool_turn_id(text[5:])
                    if normalized:
                        bucket.add(normalized)
    states: dict[str, str] = {}
    for call_id in dispatched:
        states[call_id] = "dispatched"
    for call_id in unconfirmed:
        states.setdefault(call_id, "not_confirmed")
    return states


def _make_synthetic_tool_result_message(
    *,
    tool_call_id: str,
    tool_name: str | None = None,
    reason: str,
    message: str | None = None,
    details: dict[str, Any] | None = None,
    dispatch_state: str = "unknown",
) -> Message:
    payload = build_synthetic_tool_error_payload(
        reason=reason,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        message=message,
        details=details,
        dispatch_state=dispatch_state,
    )
    return Message.tool(
        content=payload,
        tool_call_id=tool_call_id,
        name=tool_name or "unknown",
        metadata=mark_model_projection_tool_content(
            build_synthetic_tool_error_metadata(reason=reason, payload=payload)
        ),
        is_error=True,
    )


def _make_synthetic_assistant_tool_call_message(
    *,
    tool_call_id: str,
    tool_name: str | None = None,
    reason: str,
    arguments: dict[str, Any] | str | None = None,
) -> Message:
    return Message.assistant(
        "",
        tool_calls=[build_synthetic_tool_call(tool_call_id=tool_call_id, tool_name=tool_name, arguments=arguments)],
        metadata={
            "synthetic_tool_call_repair": True,
            "tool_result_repair_reason": reason,
            "exclude_from_final_context": False,
            "exclude_from_canonical_turn_transcript": False,
        },
    )


def _message_role(message: Message | None) -> str:
    return str(getattr(message, "role", "") or "").strip().lower()


def _clone_metadata(message: Message | None) -> dict[str, Any]:
    metadata = getattr(message, "metadata", None)
    return clone_json_value(metadata) if isinstance(metadata, dict) else {}


def _merge_message_metadata(message: Message, patch: dict[str, Any]) -> None:
    metadata = _clone_metadata(message)
    metadata.update(patch)
    message.metadata = metadata


def _extract_embedded_tool_calls_from_content(content: Any) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return []
    extracted: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_call_id = str(part.get("id") or part.get("tool_use_id") or "").strip()
        tool_name = str(part.get("name") or "").strip() or "unknown"
        normalized_tool_call_id = tool_call_id or f"embedded:{tool_name}:{len(extracted)}"
        if normalized_tool_call_id in seen_ids:
            continue
        seen_ids.add(normalized_tool_call_id)
        extracted.append(
            {
                "id": normalized_tool_call_id,
                "name": tool_name,
                "raw_id": tool_call_id or None,
                "source": "content.tool_use",
            }
        )
    return extracted


def _describe_boundary_message(message: Message | None) -> str:
    if message is None:
        return "end_of_history"
    role = _message_role(message) or "unknown"
    metadata = _clone_metadata(message)
    history_order = metadata.get("history_message_order")
    if history_order is None:
        history_order = metadata.get("message_order")
    if history_order is not None:
        return f"{role}(history_order={history_order})"
    preview = extract_text(getattr(message, "content", None))[:40].strip()
    if preview:
        return f"{role}({preview})"
    return role


def _pending_description(pending: dict[str, Any]) -> str:
    return (
        f"{pending.get('name')}:{pending.get('id')}@"
        f"assistant[{pending.get('assistant_index')}]/{pending.get('source')}"
    )


def sanitize_message_history(
    messages: list[Message],
    *,
    trace_context: dict[str, Any] | None = None,
    preserve_trailing_tool_call_id: str | None = None,
) -> list[Message]:
    """
    Normalize provider-visible history while preserving recursion continuity.

    Contract:
    - assistant tool_call/tool_use turns are never left unresolved.
    - missing/malformed tool results become synthetic error tool results.
    - orphan tool results are preserved by inserting a synthetic assistant tool_call
      immediately before them.

    This intentionally does *not* fail-fast on malformed tool turns. Provider
    protocol correctness is restored by explicit repair rows so the next model
    call can reason over the failure instead of the backend cutting recursion.
    """
    sanitized_messages: list[Message] = []
    pending_tool_calls: list[dict[str, Any]] = []
    restart_dispatch_states = _restart_dispatch_states_from_messages(messages)

    def close_pending_tool_calls(*, boundary_message: Message | None, reason: str) -> None:
        if not pending_tool_calls:
            return
        boundary = _describe_boundary_message(boundary_message)
        repaired = []
        for pending in list(pending_tool_calls):
            tool_call_id = str(pending.get("id") or "").strip() or f"synthetic_missing_tool_call_id_{len(sanitized_messages)}"
            tool_name = str(pending.get("name") or "unknown").strip() or "unknown"
            repaired.append(_pending_description(pending))
            # Only a restart capsule can prove whether the call had started; an
            # ordinary mid-run repair stays "unknown".
            dispatch_state = restart_dispatch_states.get(
                normalize_tool_turn_id(tool_call_id),
                "not_confirmed" if restart_dispatch_states else "unknown",
            )
            sanitized_messages.append(
                _make_synthetic_tool_result_message(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    reason=reason,
                    message=(
                        "The assistant requested a tool call, but no matching tool result was available before "
                        f"{boundary}. KAIT inserted this synthetic error tool result to keep recursion alive."
                    ),
                    details={
                        "boundary_message": boundary,
                        "pending_source": pending.get("source"),
                        "assistant_index": pending.get("assistant_index"),
                    },
                    dispatch_state=dispatch_state,
                )
            )
        pending_tool_calls.clear()
        _emit_tool_turn_repair_trace(
            event="missing_tool_result_repaired",
            tool_call_id=None,
            tool_name=None,
            reason=reason,
            severity="warning",
            repair_count=len(repaired),
            context=trace_context,
        )
        logger.warning(
            "[RecursionMixin] 🛠️ Sanitization repaired unresolved tool turn(s) before %s: %s",
            boundary,
            repaired,
        )

    def _resolve_pending_by_id_or_name(tool_message: Message) -> dict[str, Any] | None:
        actual_id = normalize_tool_turn_id(getattr(tool_message, "tool_call_id", None))
        tool_name = str(getattr(tool_message, "name", "") or "").strip()

        for i, pending in enumerate(pending_tool_calls):
            if normalize_tool_turn_id(pending.get("id")) == actual_id:
                return pending_tool_calls.pop(i)

        if tool_name:
            for i, pending in enumerate(pending_tool_calls):
                if str(pending.get("name") or "").strip() == tool_name:
                    matched = pending_tool_calls.pop(i)
                    expected_id = str(matched.get("id") or "").strip()
                    if expected_id and str(getattr(tool_message, "tool_call_id", "") or "").strip() != expected_id:
                        _merge_message_metadata(
                            tool_message,
                            {
                                "tool_call_id_repaired": True,
                                "tool_call_id_recovery_source": "pending_tool_name_match",
                                "original_tool_call_id": getattr(tool_message, "tool_call_id", None),
                            },
                        )
                        tool_message.tool_call_id = expected_id
                        logger.warning(
                            "[RecursionMixin] 🛠️ Sanitization repaired tool result id by name: tool=%s expected=%s actual=%s",
                            tool_name,
                            expected_id,
                            actual_id,
                        )
                    return matched
        return None

    def _append_orphan_tool_result(tool_message: Message, *, reason: str) -> None:
        tool_call_id = str(getattr(tool_message, "tool_call_id", "") or "").strip()
        tool_name, name_source = _infer_tool_name_from_message(tool_message)
        if tool_name != "unknown" and not _normalize_metadata_text(getattr(tool_message, "name", None)):
            tool_message.name = tool_name
            _merge_message_metadata(
                tool_message,
                {
                    "tool_name_repaired": True,
                    "tool_name_recovery_source": name_source,
                },
            )
        if not tool_call_id:
            tool_call_id = f"synthetic_orphan_tool_call_id_{len(sanitized_messages)}"
            tool_message.tool_call_id = tool_call_id
            reason = f"{reason}:missing_tool_call_id"
        sanitized_messages.append(
            _make_synthetic_assistant_tool_call_message(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                reason=reason,
                arguments={},
            )
        )
        _merge_message_metadata(
            tool_message,
            {
                "orphan_tool_result_repaired": True,
                "tool_result_repair_reason": reason,
            },
        )
        sanitized_messages.append(tool_message)
        merged_context = dict(trace_context or {})
        local_context = _message_context_identifier(tool_message)
        if local_context and not merged_context.get("source"):
            merged_context["source"] = local_context
        _log_orphan_tool_repair(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            reason=reason,
            name_source=name_source,
            context=merged_context,
        )

    def append_tool_message(tool_message: Message) -> None:
        if pending_tool_calls:
            matched = _resolve_pending_by_id_or_name(tool_message)
            if matched is not None:
                sanitized_messages.append(tool_message)
                return
            close_pending_tool_calls(
                boundary_message=tool_message,
                reason="unmatched_tool_result_before_pending_closed",
            )
        _append_orphan_tool_result(tool_message, reason="orphan_tool_result_repaired")

    def split_provider_tool_result_user_message(message: Message) -> tuple[list[Message], Message | None]:
        if _message_role(message) != "user":
            return [], message

        content = getattr(message, "content", None)
        if not isinstance(content, list):
            return [], message

        tool_messages: list[Message] = []
        remaining_parts: list[Any] = []
        for part in content:
            if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() != "tool_result":
                remaining_parts.append(part)
                continue

            tool_call_id = part.get("tool_use_id") or part.get("tool_call_id") or part.get("id")
            normalized_tool_call_id = normalize_tool_turn_id(tool_call_id)
            pending_match = next(
                (
                    pending
                    for pending in pending_tool_calls
                    if normalize_tool_turn_id(pending.get("id")) == normalized_tool_call_id
                ),
                None,
            )
            if pending_match is None and len(pending_tool_calls) == 1:
                pending_match = pending_tool_calls[0]

            final_tool_call_id = tool_call_id or (pending_match.get("id") if pending_match is not None else None)
            final_name = (
                part.get("name")
                or part.get("tool_name")
                or getattr(message, "name", None)
                or (pending_match.get("name") if pending_match is not None else None)
            )

            tool_messages.append(
                Message(
                    role="tool",
                    content=part.get("content"),
                    tool_call_id=final_tool_call_id,
                    name=final_name,
                    metadata=mark_model_projection_tool_content(_clone_metadata(message)),
                )
            )

        residual_message: Message | None = None
        if remaining_parts:
            residual_message = Message(
                role="user",
                content=remaining_parts,
                name=getattr(message, "name", None),
                metadata=_clone_metadata(message) or None,
            )
        return tool_messages, residual_message

    def _track_assistant_tool_calls(msg: Message) -> None:
        assistant_index = len(sanitized_messages) - 1
        normalized_candidates: list[dict[str, Any]] = []
        explicit_tool_calls = getattr(msg, "tool_calls", None)
        if isinstance(explicit_tool_calls, list):
            for tc in explicit_tool_calls:
                if not isinstance(tc, dict):
                    continue
                tc_id = tc.get("id") or tc.get("tool_use_id") or tc.get("tool_call_id")
                if not tc_id:
                    tc_id = f"synthetic_missing_tool_call_id_{assistant_index}_{len(normalized_candidates)}"
                    tc["id"] = tc_id
                normalized_candidates.append(
                    {
                        "id": tc_id,
                        "name": tc.get("function", {}).get("name") or tc.get("name") or "unknown",
                        "source": "tool_calls",
                    }
                )

        embedded_tool_calls = _extract_embedded_tool_calls_from_content(getattr(msg, "content", None))
        seen_call_ids = {normalize_tool_turn_id(candidate["id"]) for candidate in normalized_candidates}
        for embedded in embedded_tool_calls:
            if normalize_tool_turn_id(embedded["id"]) in seen_call_ids:
                continue
            normalized_candidates.append(
                {
                    "id": embedded["raw_id"] or embedded["id"],
                    "name": embedded["name"],
                    "source": embedded["source"],
                }
            )

        for candidate in normalized_candidates:
            tc_id = str(candidate.get("id") or "").strip()
            if not tc_id:
                continue
            pending_tool_calls.append(
                {
                    "id": tc_id,
                    "name": candidate.get("name") or "unknown",
                    "assistant_index": assistant_index,
                    "source": candidate.get("source") or "unknown",
                }
            )

    for msg in messages:
        role = _message_role(msg)

        if pending_tool_calls:
            tool_messages, residual_user_message = split_provider_tool_result_user_message(msg)
            if tool_messages:
                for tool_message in tool_messages:
                    append_tool_message(tool_message)
                if residual_user_message is None:
                    continue
                msg = residual_user_message
                role = _message_role(msg)

        if role == "tool":
            append_tool_message(msg)
            continue

        if pending_tool_calls:
            close_pending_tool_calls(
                boundary_message=msg,
                reason="missing_tool_result_before_boundary",
            )

        sanitized_messages.append(msg)

        if role == "assistant":
            _track_assistant_tool_calls(msg)

    if pending_tool_calls:
        preserved_tool_call_id = normalize_tool_turn_id(preserve_trailing_tool_call_id)
        if preserved_tool_call_id:
            pending_tool_calls[:] = [
                pending
                for pending in pending_tool_calls
                if normalize_tool_turn_id(pending.get("id")) != preserved_tool_call_id
            ]
        close_pending_tool_calls(boundary_message=None, reason="missing_tool_result_at_end_of_history")

    return sanitized_messages
