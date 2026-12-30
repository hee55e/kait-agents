"""The caller's live, model-visible current turn at the spawn occurrence.

A ``context: fork`` worker must inherit what the parent can actually see when
it calls ``subagent`` - not only what is already durable. The parent's live
loop owns that: ``RecursionRunner.messages`` is exactly the model-visible
message list handed to the provider, and it already contains this turn's
in-flight assistant/tool messages, which no durable row carries yet.

The loop publishes a reference to that list into the tool execution context
(``subagent_current_turn``), the ``subagent`` handler forwards it to the
capture owner, and the CANONICAL snapshot owner
(``parent_session_snapshot_lifecycle``) composes it with the durable rows and
applies the one disclosure projection. Nothing here decides disclosure: this
module only converts live provider messages into the canonical history-row
shape and states the occurrence boundary.

Deliberately dependency-light (no worker/pydantic imports at module level) so
the ordinary chat path can never be broken by a mixed-version hot reload.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

CURRENT_TURN_CONTEXT_KEY: Final[str] = "subagent_current_turn"
# How the caller's live turn was obtained. Anything other than "present" means
# the worker did NOT inherit what its parent could see at the occurrence, which
# the snapshot owner receipts and the finality owner turns into `incomplete`.
CURRENT_TURN_PRESENT: Final[str] = "present"
CURRENT_TURN_MISSING: Final[str] = "missing"
CURRENT_TURN_MALFORMED: Final[str] = "malformed"
CURRENT_TURN_IDENTITY_MISMATCH: Final[str] = "identity_mismatch"
CURRENT_TURN_EMPTY: Final[str] = "empty"
# Roles the canonical snapshot projection understands. Anything else (system,
# developer, ...) is dropped by that projection, never re-labelled here.
_KNOWN_ROLES: Final[frozenset[str]] = frozenset({"user", "assistant", "tool", "system", "ai"})


def _attr(source: Any, name: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def _row_from_message(message: Any) -> dict[str, Any] | None:
    """Canonical history-row shape for one live provider message."""
    role = str(_attr(message, "role") or _attr(message, "sender_type") or "").strip().lower()
    if role not in _KNOWN_ROLES:
        return None
    content = _attr(message, "content")
    tool_calls = _attr(message, "tool_calls")
    tool_call_id = _attr(message, "tool_call_id")
    row: dict[str, Any] = {
        "role": "assistant" if role == "ai" else role,
        "content": content,
        # Marks a row that has NOT been persisted yet, so the snapshot owner can
        # treat an unfinished tool call as pending instead of completed.
        "_current_turn": True,
    }
    if isinstance(tool_calls, list) and tool_calls:
        row["tool_calls"] = [dict(call) if isinstance(call, Mapping) else call for call in tool_calls]
    if tool_call_id:
        row["tool_call_id"] = str(tool_call_id)
    name = _attr(message, "name")
    if name:
        row["name"] = str(name)
    metadata = _attr(message, "metadata") or _attr(message, "message_metadata")
    if isinstance(metadata, Mapping):
        row["message_metadata"] = dict(metadata)
    return row


def current_turn_rows_from_context(
    context: Mapping[str, Any] | None,
    *,
    expected_execution_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(rows, boundary) of the caller's live turn; boundary always states the STATUS.

    The boundary names the exact occurrence the fork was taken at, so a resumed
    or restarted worker keeps the same frozen view instead of drifting forward.

    ``expected_execution_id`` is the calling execution the snapshot is being
    taken for. A projection published by ANOTHER execution (a stale ContextVar
    carried across an async boundary, a nested/other turn) is refused outright:
    its messages are not this occurrence's context and are never relabelled
    with the caller's identity. Every non-``present`` status yields empty rows
    and is carried to the snapshot owner as an explicit absence.
    """
    if not isinstance(context, Mapping):
        return [], {"current_turn_status": CURRENT_TURN_MISSING}
    projection = context.get(CURRENT_TURN_CONTEXT_KEY)
    if projection is None:
        return [], {"current_turn_status": CURRENT_TURN_MISSING}
    if not isinstance(projection, Mapping):
        return [], {"current_turn_status": CURRENT_TURN_MALFORMED}
    messages = projection.get("messages")
    if not isinstance(messages, list):
        return [], {"current_turn_status": CURRENT_TURN_MALFORMED}
    published_execution_id = str(projection.get("execution_id") or "").strip() or None
    if expected_execution_id is not None and published_execution_id != str(expected_execution_id):
        return [], {
            "current_turn_status": CURRENT_TURN_IDENTITY_MISMATCH,
            "published_execution_id": published_execution_id,
            "expected_execution_id": str(expected_execution_id),
        }
    rows: list[dict[str, Any]] = []
    for message in messages:
        row = _row_from_message(message)
        if row is not None:
            rows.append(row)
    boundary = {
        "current_turn_status": CURRENT_TURN_PRESENT if rows else CURRENT_TURN_EMPTY,
        "live_basis": "live_model_visible_turn",
        "parent_execution_id": published_execution_id,
        "parent_tool_call_id": str(context.get("tool_call_id") or "") or None,
        "live_message_count": len(messages),
        "live_rows": len(rows),
        "context_prefix_count": projection.get("initial_message_count"),
    }
    return rows, {key: value for key, value in boundary.items() if value is not None}


__all__ = [
    "CURRENT_TURN_CONTEXT_KEY",
    "CURRENT_TURN_EMPTY",
    "CURRENT_TURN_IDENTITY_MISMATCH",
    "CURRENT_TURN_MALFORMED",
    "CURRENT_TURN_MISSING",
    "CURRENT_TURN_PRESENT",
    "current_turn_rows_from_context",
]
