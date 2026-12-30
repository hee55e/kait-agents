"""Input injection helpers for ConversationService."""

from __future__ import annotations

from typing import Any

from kait_os_main.schemas.conversation import ConversationTurnRequest


def resolve_non_terminal_route(
    *,
    processed: dict[str, Any],
    request: ConversationTurnRequest,
) -> tuple[str | None, str | None, Any | None, None]:
    """
    Resolve non-terminal stream event routing.

    Returns:
        route_type, emit_event_name, emit_payload, pending_input_injection
    """

    event_type = processed.get("event")
    if event_type == "ai_attachment":
        return "emit", "ai_attachment", processed.get("data"), None
    if event_type == "grounding_metadata":
        return "emit", "grounding_metadata", processed.get("data"), None
    if event_type == "input_injection":
        injection_data = processed.get("data", {})
        normalized_payload = dict(injection_data) if isinstance(injection_data, dict) else {}
        normalized_payload["end_current_turn"] = False
        return "emit", "input_injection", normalized_payload, None
    if event_type == "input_consumed":
        consumed_payload = processed.get("data", {})
        return "emit", "input_consumed", consumed_payload if isinstance(consumed_payload, dict) else {}, None

    if event_type == "input_injection_turn_start":
        turn_start_payload = processed.get("data", {})
        return (
            "emit",
            "input_injection_turn_start",
            turn_start_payload if isinstance(turn_start_payload, dict) else {},
            None,
        )
    if processed.get("raw"):
        return "raw_passthrough", None, None, None
    return None, None, None, None
