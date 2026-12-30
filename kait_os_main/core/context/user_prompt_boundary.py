"""Request-local layout hints. Not role, content or permission authority."""
from __future__ import annotations

from dataclasses import dataclass

from kait_os_main.core.context.continuation_envelope import (
    is_queued_notification,
    synthetic_turn_start_source,
)
from kait_os_main.core.context.message_timestamps import (
    USER_PROMPT_RUNTIME_SUFFIX,
    owner_prompt_metadata,
)


@dataclass(frozen=True, slots=True)
class UserPromptBoundary:
    message_id: str
    suffix: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InvocationTail:
    ledger: str
    iteration: int | None = None
    attempt: int = 0
    execution: str = ""
    turn: str = ""
    processor: str = ""
    receipt: str | None = None
    recursion: str | None = None
    graph_group: str | None = None
    branch: str | None = None
    activated: int | None = None
    rebind: str | None = None


def _queued_continuation_turn_runtime_suffix(response, state, start):
    """The runtime suffix for a queued continuation that opens a new execution.

    Same snapshot contract as an owner turn, but the row stays a synthetic
    model-context actor input: never owner_user, never user-visible. Only the
    exact scheduler sources with their own continuation metadata qualify.
    """
    if not isinstance(state, dict):
        return None
    data = state.get("execution_input_data")
    # Notifications have no bubble time, even when owner timestamps are on.
    if (not isinstance(data, dict) or not data.get("current_turn_user_message_id")
            or response.pre_input_context or start != 3 or not state.get("session_id") or state.get("world_session_id")):
        return None
    info = data.get("metadata")
    if not isinstance(info, dict) or not is_queued_notification(info, response.user_prompt[1:start - 1], admission=True):
        return None
    source, actor = info["source"], info["actor"]
    for other in (data, state.get("request_metadata"), state):
        if not isinstance(other, dict):
            continue
        other_actor = other.get("actor")
        if other_actor and (not isinstance(other_actor, dict) or any(
            other_actor.get(key) != actor.get(key) for key in ("kind", "id", "origin")
        )):
            return None
        if any(other.get(key) not in (None, "", source) for key in ("source", "request_source")):
            return None
    suffix = response.user_prompt[start:]
    if all(isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in suffix):
        return suffix
    return None


def _synthetic_turn_start_runtime_suffix(response, state, start):
    """The runtime suffix for a synthetic turn start that opens a new execution.

    Goal/restart/trigger/delegate/cohort turns are scheduled on the owner's
    behalf and the live wire wraps them in ``<user_input>`` plus the turn-start
    suffix exactly like an owner turn. The row stays a synthetic actor input:
    only the per-turn metadata's own actor shape (plus, for projected sources,
    the projection identity or the scheduler record) qualifies it. A bare
    ``source`` string never does.
    """
    if not isinstance(state, dict):
        return None
    data = state.get("execution_input_data")
    if (not isinstance(data, dict) or not data.get("current_turn_user_message_id")
            or response.pre_input_context or start != 3 or not state.get("session_id") or state.get("world_session_id")):
        return None
    info = data.get("metadata")
    if not isinstance(info, dict):
        return None
    source = synthetic_turn_start_source(info)
    if source is None:
        return None
    # The per-turn copies must not contradict the source they claim. A
    # request-level copy may still describe the parent request, so only the
    # turn's own input data is authoritative here.
    for other in (data, info):
        if any(other.get(key) not in (None, "", source) for key in ("source", "request_source")):
            return None
    suffix = response.user_prompt[start:]
    if all(isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in suffix):
        return suffix
    return None


def _owner_turn_runtime_suffix(response, state, start):
    """The runtime suffix after ``</user_input>`` for an ordinary owner turn.

    One gate for both the request-local boundary hint and the durable snapshot:
    a row the replay path does not re-envelope must not carry a suffix, and a
    row it does must carry the exact one the live wire used.
    """
    if not isinstance(state, dict):
        return None
    data = state.get("execution_input_data")
    if (not isinstance(data, dict) or not data.get("current_turn_user_message_id")
            or response.pre_input_context or start <= 2 or not state.get("session_id") or state.get("world_session_id")):
        return None
    # A clock is not evidence of authorship. Require an actual owner actor
    # and reject a contradictory source in any copy of the request.
    owner = False
    for info in (data.get("metadata"), data, state.get("request_metadata"), state):
        if info is None:
            continue
        if not isinstance(info, dict) or not owner_prompt_metadata(info):
            return None
        owner |= isinstance(info.get("actor"), dict)
    if not owner:
        return None
    suffix = response.user_prompt[start:]
    if all(isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in suffix):
        return suffix
    return None


def _turn_runtime_suffix(response, state, start):
    # [] means a real envelope with all optional blocks off. None means no receipt.
    parts = response.user_prompt
    if (not isinstance(parts, list) or not 2 < start <= len(parts)
            or parts[0] != {"type": "text", "text": "<user_input>"}
            or parts[start - 1] != {"type": "text", "text": "</user_input>"}):
        return None
    suffix = _owner_turn_runtime_suffix(response, state, start)
    if suffix is not None:
        return suffix
    suffix = _queued_continuation_turn_runtime_suffix(response, state, start)
    if suffix is not None:
        return suffix
    return _synthetic_turn_start_runtime_suffix(response, state, start)


def mark_user_boundary(response, state, start):
    """The builder knows the cut; never discover it by searching untrusted XML."""
    suffix = _turn_runtime_suffix(response, state, start)
    if suffix is not None:
        data = state["execution_input_data"]
        response._user_prompt_boundary = UserPromptBoundary(
            str(data["current_turn_user_message_id"]), tuple(p["text"] for p in suffix)
        )


def capture_user_prompt_runtime_suffix(response, state, start):
    """Freeze the runtime suffix the live wire carried after ``</user_input>``.

    The next turn replays this row from durable history. Without the same
    suffix the replayed prefix diverges at this message and every later cached
    token is lost, so the suffix is stored once per turn beside the row's
    metadata rather than inside the user's own words.
    """
    suffix = _turn_runtime_suffix(response, state, start)
    if suffix is None:
        return
    data = state["execution_input_data"]
    if data.get(USER_PROMPT_RUNTIME_SUFFIX):
        return
    data[USER_PROMPT_RUNTIME_SUFFIX] = {
        "message_id": str(data["current_turn_user_message_id"]),
        "parts": [p["text"] for p in suffix],
    }


def carry_boundary(source, target):
    boundary = getattr(source, "_user_prompt_boundary", None)
    if isinstance(boundary, UserPromptBoundary):
        target._user_prompt_boundary = boundary
    return target
