"""Tool-phase settlement performed before a recursion actor-input boundary."""

from __future__ import annotations

from typing import Protocol

from kait_os_main.core.common.processor_termination import ProcessorTerminationClass, build_processor_termination_payload
from kait_os_main.core.common.tool_events import TOOL_EVENT_RESULT, TOOL_EVENT_ERROR
from kait_os_main.core.common.tool_turn_repair import normalize_tool_turn_id
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.schemas.message import Message
from . import finalized_tool_fold_batch


class InputToolPhaseCycle(Protocol):
    group_id: str
    tool_events: list[dict[str, object]]
    tool_calls: list[dict[str, object]]
    provider_history_tool_calls: list[dict[str, object]] | None


def normalize_tool_call_identity(
    tool_call: dict[str, object],
) -> tuple[str | None, str]:
    tool_call_id = str(
        tool_call.get("id") or tool_call.get("tool_use_id") or ""
    ).strip() or None
    raw_function = tool_call.get("function")
    function_payload = raw_function if isinstance(raw_function, dict) else {}
    tool_name = str(function_payload.get("name") or tool_call.get("name") or "").strip()
    return tool_call_id, tool_name


def split_tool_calls_by_completed_events(
    tool_calls: list[dict[str, object]] | None,
    tool_events: list[dict[str, object]] | None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    original_tool_calls = list(tool_calls or [])
    if not original_tool_calls:
        return [], []

    unresolved_indices = set(range(len(original_tool_calls)))
    id_to_index: dict[str, int] = {}
    name_to_indices: dict[str, list[int]] = {}
    for index, tool_call in enumerate(original_tool_calls):
        tool_call_id, tool_name = normalize_tool_call_identity(tool_call)
        if tool_call_id:
            id_to_index[tool_call_id] = index
        if tool_name:
            name_to_indices.setdefault(tool_name, []).append(index)

    for event in tool_events or []:
        if not isinstance(event, dict) or event.get("event") not in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}:
            continue
        raw_event_data = event.get("data")
        event_data = raw_event_data if isinstance(raw_event_data, dict) else {}
        tool_call_id = str(
            event_data.get("tool_call_id") or event_data.get("tool_use_id") or ""
        ).strip()
        if tool_call_id:
            matched_index = id_to_index.get(tool_call_id)
            if matched_index is not None and matched_index in unresolved_indices:
                unresolved_indices.discard(matched_index)
                continue
        tool_name = str(event_data.get("tool_name") or event_data.get("name") or "").strip()
        candidate_indices = [
            index
            for index in name_to_indices.get(tool_name, [])
            if index in unresolved_indices
        ]
        if tool_name and len(candidate_indices) == 1:
            unresolved_indices.discard(candidate_indices[0])

    resolved = [
        tool_call
        for index, tool_call in enumerate(original_tool_calls)
        if index not in unresolved_indices
    ]
    unresolved = [
        tool_call
        for index, tool_call in enumerate(original_tool_calls)
        if index in unresolved_indices
    ]
    return resolved, unresolved


def build_interrupted_tool_result_payload(*, steering_preview: str) -> str:
    normalized_preview = str(steering_preview or "").strip()
    if not normalized_preview:
        return "Interrupted by steering input before the tool returned a final result."
    return (
        "Interrupted by steering input before the tool returned a final result. "
        f"Latest steering: {normalized_preview[:200]}"
    )


def build_interrupted_tool_result_events(
    tool_calls: list[dict[str, object]] | None,
    *,
    steering_preview: str,
) -> list[dict[str, object]]:
    interrupted_result = build_interrupted_tool_result_payload(
        steering_preview=steering_preview
    )
    interrupted_events: list[dict[str, object]] = []
    for tool_call in tool_calls or []:
        tool_call_id, tool_name = normalize_tool_call_identity(tool_call)
        if not tool_call_id or not tool_name:
            continue
        termination_details = {
            "producer": "recursion_journal",
            "event_type": TOOL_EVENT_RESULT,
            "reason": "input_injection",
            "tool_name": tool_name,
            "tool_call_id": tool_call_id,
            "steering_preview": str(steering_preview or "")[:200],
        }
        interrupted_events.append(
            {
                "event": TOOL_EVENT_RESULT,
                "data": {
                    "tool_name": tool_name,
                    "tool_call_id": tool_call_id,
                    "tool_args": clone_json_value(tool_call.get("args", {})),
                    "result": interrupted_result,
                    "status": "interrupted",
                    "interrupted": True,
                    "interrupted_reason": "input_injection",
                    "message": "Interrupted by steering input before the tool returned a final result.",
                    "processor_termination": build_processor_termination_payload(
                        ProcessorTerminationClass.USER_INTERRUPT,
                        details=clone_json_value(termination_details or {}),
                    ),
                },
            }
        )
    return interrupted_events


def completed_tool_event_identity(event: dict[str, object]) -> str | None:
    raw_event_data = event.get("data")
    event_data = raw_event_data if isinstance(raw_event_data, dict) else {}
    return normalize_tool_turn_id(
        event_data.get("tool_call_id")
        or event_data.get("tool_use_id")
        or event_data.get("id")
    )


def has_model_visible_completed_tool_result(
    messages: list[Message],
    group_id: str,
    event: dict[str, object],
) -> bool:
    tool_call_id = completed_tool_event_identity(event)
    if not tool_call_id:
        return False

    for message in messages:
        if str(getattr(message, "role", "") or "").strip().lower() != "tool":
            continue
        if normalize_tool_turn_id(getattr(message, "tool_call_id", None)) != tool_call_id:
            continue
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        if str(metadata.get("recursion_occurrence_group") or "").strip() != group_id:
            continue
        if metadata.get("synthetic_tool_result") is True:
            continue
        if str(metadata.get("tool_result_repair_reason") or "").strip():
            continue
        return True
    return False


def select_completed_events_missing_model_visible_result(
    messages: list[Message],
    group_id: str,
    completed_events: list[dict[str, object]],
) -> list[dict[str, object]]:
    selected: list[dict[str, object]] = []
    selected_identities: set[str] = set()
    for event in completed_events:
        raw_event_data = event.get("data")
        event_data = raw_event_data if isinstance(raw_event_data, dict) else {}
        if event_data.get("tool_call_id_mismatch_rejected") is True:
            continue
        tool_call_id = completed_tool_event_identity(event)
        if tool_call_id and tool_call_id in selected_identities:
            continue
        if has_model_visible_completed_tool_result(messages, group_id, event):
            continue
        selected.append(event)
        if tool_call_id:
            selected_identities.add(tool_call_id)
    return selected


def prepare_tool_phase_before_input_injection(
    cycle: InputToolPhaseCycle,
    *,
    messages: list[Message],
    steering_preview: str,
) -> list[dict[str, object]]:

    residual_event_count = sum(
        1
        for event in (cycle.tool_events or [])
        if isinstance(event, dict) and event.get("event") not in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}
    )
    all_completed_events = [
        event
        for event in (cycle.tool_events or [])
        if isinstance(event, dict) and event.get("event") in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}
    ]
    completed_events = select_completed_events_missing_model_visible_result(
        messages, cycle.group_id,
        all_completed_events,
    )
    _, unresolved_tool_calls = split_tool_calls_by_completed_events(
        cycle.tool_calls,
        all_completed_events,
    )
    interrupted_events = build_interrupted_tool_result_events(
        unresolved_tool_calls,
        steering_preview=steering_preview,
    )
    finalizing_events = finalized_tool_fold_batch.merge_events_by_original_ordinal(
        actual_events=[*completed_events, *interrupted_events],
        virtual_events=[],
        calls=cycle.provider_history_tool_calls or cycle.tool_calls,
    )
    if not finalizing_events:
        cycle.tool_events = []
        cycle.tool_calls = []
        cycle.provider_history_tool_calls = []
        return []

    import logging

    logging.getLogger(__package__).info(
        "[Recursion] Closing tool phase before input injection: completed=%s interrupted=%s discarded_residue=%s",
        len(completed_events),
        len(interrupted_events),
        residual_event_count,
    )
    return finalizing_events


__all__ = [
    "build_interrupted_tool_result_events",
    "build_interrupted_tool_result_payload",
    "prepare_tool_phase_before_input_injection",
    "completed_tool_event_identity",
    "has_model_visible_completed_tool_result",
    "normalize_tool_call_identity",
    "select_completed_events_missing_model_visible_result",
    "split_tool_calls_by_completed_events",
]
