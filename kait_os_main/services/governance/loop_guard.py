from __future__ import annotations

import re
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.message_actor import get_actor_metadata
from kait_os_main.services.governance.contracts import ACTION_INJECT, GuardDecision


def normalize_injection_text(value: Any) -> str:
    text = extract_text(value) if not isinstance(value, str) else value
    normalized = re.sub(r"\s+", " ", str(text or "").strip().lower())
    return normalized


def _row_order(row: dict[str, Any]) -> int | None:
    for key in ("message_order", "order", "sequence"):
        value = row.get(key)
        if isinstance(value, (int, float)):
            return int(value)
    return None


def _row_turn_id(row: dict[str, Any]) -> str | None:
    for key in ("turn_id", "trace_turn_id"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    metadata = row.get("message_metadata") if isinstance(row.get("message_metadata"), dict) else row.get("metadata")
    if isinstance(metadata, dict) and metadata.get("turn_id") not in (None, ""):
        return str(metadata.get("turn_id"))
    return None


def _is_owner_human_input_row(row: dict[str, Any]) -> bool:
    metadata = row.get("message_metadata") if isinstance(row.get("message_metadata"), dict) else row.get("metadata")
    actor = get_actor_metadata(metadata if isinstance(metadata, dict) else None)
    if isinstance(actor, dict):
        return actor.get("kind") == "owner_user" and actor.get("origin") == "human_input"
    role = str(row.get("role") or row.get("sender_type") or "").strip().lower()
    return role == "user"


def has_owner_input_after_reviewed_turn(
    history_rows: list[dict[str, Any]],
    *,
    reviewed_turn_id: str | None = None,
    reviewed_message_order: int | None = None,
) -> bool:
    """Return true when owner human input appears after the reviewed boundary."""

    if not history_rows:
        return False
    reviewed_turn_text = str(reviewed_turn_id).strip() if reviewed_turn_id else None
    seen_reviewed_turn = reviewed_turn_text is None
    for row in history_rows:
        if not isinstance(row, dict):
            continue
        order = _row_order(row)
        if reviewed_message_order is not None and order is not None:
            if order <= reviewed_message_order:
                continue
            if _is_owner_human_input_row(row):
                return True
            continue

        row_turn_id = _row_turn_id(row)
        if reviewed_turn_text is not None and not seen_reviewed_turn:
            if row_turn_id == reviewed_turn_text:
                seen_reviewed_turn = True
            continue
        if seen_reviewed_turn and _is_owner_human_input_row(row):
            return True
    return False


def owner_input_event_after_reviewed_turn(
    history_rows: list[dict[str, Any]],
    *,
    reviewed_turn_id: str | None = None,
    reviewed_message_order: int | None = None,
) -> dict[str, Any] | None:
    """Return the newest Owner human input row after the reviewed boundary.

    Same boundary rule as :func:`has_owner_input_after_reviewed_turn`, but the
    matching row is returned so a scheduling disposition can deduplicate resumes
    by the exact input event that authorized them.
    """

    if not history_rows:
        return None
    reviewed_turn_text = str(reviewed_turn_id).strip() if reviewed_turn_id else None
    seen_reviewed_turn = reviewed_turn_text is None
    matching: dict[str, Any] | None = None
    for row in history_rows:
        if not isinstance(row, dict):
            continue
        order = _row_order(row)
        if reviewed_message_order is not None and order is not None:
            if order <= reviewed_message_order:
                continue
            if _is_owner_human_input_row(row):
                matching = row
            continue

        row_turn_id = _row_turn_id(row)
        if reviewed_turn_text is not None and not seen_reviewed_turn:
            if row_turn_id == reviewed_turn_text:
                seen_reviewed_turn = True
            continue
        if seen_reviewed_turn and _is_owner_human_input_row(row):
            matching = row
    return matching


def _max_int(config: dict[str, Any], key: str, default: int) -> int:
    try:
        return max(1, int(config.get(key, default)))
    except Exception:
        return default


def evaluate_decision_loop_guard(
    *,
    recent_decisions: list[Any],
    guard_config: dict[str, Any] | None,
    next_action: str,
    next_message: Any | None = None,
) -> GuardDecision:
    """Evaluate pure MVP loop guards using recent decision-like objects.

    `recent_decisions` may contain ORM rows, dataclasses, or dictionaries. Only
    action/message_payload fields are read. The function is DB-free by design.
    """

    config = guard_config if isinstance(guard_config, dict) else {}
    max_cycles = _max_int(config, "max_cycles_per_owner_turn", 3)
    max_consecutive = _max_int(config, "max_consecutive_injections", 3)
    stop_on_repeated = bool(config.get("stop_on_repeated_message", True))

    if len(recent_decisions) >= max_cycles:
        return GuardDecision(False, "max_cycles_per_owner_turn_exceeded", {"max_cycles_per_owner_turn": max_cycles})

    if next_action != ACTION_INJECT:
        return GuardDecision(True)

    consecutive = 0
    previous_messages: list[str] = []
    for decision in recent_decisions:
        if isinstance(decision, dict):
            action = decision.get("action")
            message_payload = decision.get("message_payload")
        else:
            action = getattr(decision, "action", None)
            message_payload = getattr(decision, "message_payload", None)
        if action == ACTION_INJECT:
            consecutive += 1
            normalized = normalize_injection_text(message_payload)
            if normalized:
                previous_messages.append(normalized)
        else:
            break

    if consecutive >= max_consecutive:
        return GuardDecision(False, "max_consecutive_injections_exceeded", {"max_consecutive_injections": max_consecutive})

    normalized_next = normalize_injection_text(next_message)
    if stop_on_repeated and normalized_next and normalized_next in previous_messages:
        return GuardDecision(False, "repeated_injection_message", {"message": normalized_next})

    return GuardDecision(True)
