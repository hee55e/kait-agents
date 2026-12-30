"""Presentation only: a notification never establishes an actor or authority.

Scheduler turns have a row-bound suffix; in-loop journal facts never had one.
Both carry JSON result text, not markup for the history input cleaner.
"""
from __future__ import annotations

import json
from typing import Any

_SHELL = "shell_background_task_terminal_continuation"
_TOOL = "tool_background_task_terminal_continuation"
_WORKER = "worker_fact_terminal_parent_continuation"
# event -> scheduler, journal source, tag, identity attribute, result tag, optional attribute
_LAYOUTS = {
    "shell_background_terminal": (_SHELL, "shell_background_task_terminal", "shell_background_task_notification",
                                  "command_id", "shell_result", "exit_code"),
    "shell_output_match": (_SHELL, "shell_output_match", "shell_output_notification",
                           "command_id", "matched_output", "notification_seq"),
    "tool_background_terminal": (_TOOL, "tool_background_task_terminal", "tool_background_task_notification",
                                 "tool_task_id", "tool_result", "action"),
    "worker_terminal": (_WORKER, _WORKER, _WORKER, "ticket_id", "worker_result", "elapsed_ms"),
}
_DECODER = json.JSONDecoder()


def _matches(text: str, event: str, identifier: str, *, live: bool, tool: str | None = None) -> bool:
    scheduler, _, tag, key, result, optional = _LAYOUTS[event]
    # The builders JSON-quote attributes (not XML escaping). Parse only the
    # header and check the result delimiters; never parse or rewrite the body.
    end = text.find("\n")
    if end < 1 or text[end - 1] != ">" or not text.startswith(f"<{tag} "):
        return False
    header = text[:end - 1]
    expected = {"event_type": event}
    if scheduler == _WORKER:
        expected["delivery_mode"] = "live_steering" if live else "queued_continuation"
    elif scheduler == _TOOL:
        expected["tool_name"] = tool
    expected[key] = identifier
    if event != "shell_output_match":
        expected["status"] = None
    pos = len(tag) + 1
    for name, value in (*expected.items(), (optional, None)):
        if name == optional and pos == len(header):
            break
        if not header.startswith(f' {name}="', pos):
            return False
        try:
            actual, pos = _DECODER.raw_decode(header, pos + len(name) + 2)
        except ValueError:
            return False
        if value is not None and actual != value or name == "tool_name" and not actual.strip():
            return False
    return (pos == len(header) and f"\n<{result}>\n" in text
            and text.endswith(f"\n</{result}>\n</{tag}>"))


def _notification_actor(metadata: dict[str, Any], parts: list[Any]) -> dict[str, Any] | None:
    actor = metadata.get("actor")
    if (
        metadata.get("is_meta") is True and metadata.get("visibility") == "model_context"
        and metadata.get("user_visible_projection") is False and not metadata.get("durable_owner_input_boundary")
        and isinstance(actor, dict) and isinstance(actor.get("id"), str) and actor["id"].strip()
        and len(parts) == 1 and isinstance(parts[0], dict) and parts[0].get("type") == "text"
        and isinstance(parts[0].get("text"), str)
    ):
        return actor
    return None


def is_live_notification(metadata: dict[str, Any], parts: list[Any]) -> bool:
    actor = _notification_actor(metadata, parts)
    if not actor:
        return False
    if actor.get("kind") == "worker_fact":
        if not (
            actor.get("origin") == _WORKER and metadata.get("ticket_id") == actor["id"]
            and metadata.get("projection_kind") == "worker_fact_actor_input"
            and metadata.get("projection_source") == _WORKER
            and metadata.get("input_injection_owner") == "runtime_actor_input"
            and metadata.get("durable_actor_input_boundary") is True
        ):
            return False
    elif not (
        actor.get("kind") == "tool_result" and actor.get("origin") == "tool_output"
        and metadata.get("input_injection_owner") == "tool_background_task_journal_fact"
        and metadata.get("durable_owner_input_boundary") is False and not metadata.get("durable_actor_input_boundary")
        and not metadata.get("projection_kind") and not metadata.get("projection_source")
    ):
        return False
    source = metadata.get("request_source", metadata.get("source"))
    if metadata.get("source", source) != source:
        return False
    return any(
        source == journal and (scheduler == _WORKER) == (actor["kind"] == "worker_fact")
        and metadata.get("event_type", event) == event and _matches(parts[0]["text"], event, actor["id"], live=True)
        for event, (scheduler, journal, *_) in _LAYOUTS.items()
    )


def is_queued_notification(metadata: dict[str, Any], parts: list[Any], *, admission: bool = False) -> bool:
    source = metadata.get("source") if admission else metadata.get("source", metadata.get("request_source"))
    actor = _notification_actor(metadata, parts)
    if not (
        actor and isinstance(source, str) and source in (_SHELL, _TOOL, _WORKER)
        and metadata.get("request_source", source) == source == actor.get("origin")
        and actor.get("kind") == ("worker_fact" if source == _WORKER else "tool_result")
        and not metadata.get("durable_actor_input_boundary") and not metadata.get("input_injection_owner")
        and not metadata.get("projection_kind")
    ):
        return False
    if any(key in metadata for key in (_SHELL, _TOOL, _WORKER) if key != source):
        return False
    record = metadata.get(source)
    if admission or source in metadata:
        if not isinstance(record, dict) or not record.get("event_type") or metadata.get("event_type") != record["event_type"]:
            return False
    tool = None
    if source == _TOOL:
        name = actor.get("name")
        if not isinstance(name, str) or not name.endswith(" background task"):
            return False
        tool = name.removesuffix(" background task")
        if not tool or (record is not None and record.get("tool_name") != tool):
            return False
    return any(
        source == scheduler and metadata.get("event_type", event) == event
        and (record is None or record.get(key) == actor["id"])
        and _matches(parts[0]["text"], event, actor["id"], live=False, tool=tool)
        for event, (scheduler, _, _, key, _, _) in _LAYOUTS.items()
    )


# Synthetic turn-start rows: the runtime schedules them on the owner's behalf and
# they open a new execution (not an in-loop injection). The live wire wraps them
# in <user_input> and appends the turn-start runtime suffix exactly like an owner
# turn, so the replay path must rebuild the same envelope. A bare request_source
# string is never evidence: each source must also carry the actor shape its own
# scheduler writes.
_TURN_START_ACTORS = {
    "restart_continuation": ("owner_user", "supervisor_injection"),
    "goal_continuation": ("resident_ai", "trigger_input"),
    "trigger": ("resident_ai", "trigger_input"),
    "agent_delegate_tool": ("resident_ai", "delegate_callback"),
    "ai_network_batch_ready_parent_continuation": ("resident_ai", "supervisor_injection"),
}
_TURN_START_PROJECTION_SOURCES = frozenset({
    "restart_continuation",
    "ai_network_batch_ready_parent_continuation",
})


def synthetic_turn_start_source(metadata: dict[str, Any]) -> str | None:
    """Return the scheduler source when this row is a synthetic turn start.

    Evidence is required per source: the actor shape plus, for the projected
    sources, either the model-context projection identity or the scheduler's own
    record/flag. ``is_meta``/``visibility`` are not required for trigger and
    delegate callbacks, which carry no projection identity yet are still
    enveloped by the live wire as the turn's user message.
    """
    if not isinstance(metadata, dict) or metadata.get("input_injection_owner"):
        return None
    actor = metadata.get("actor")
    if not isinstance(actor, dict):
        return None
    source = str(metadata.get("request_source") or metadata.get("source") or "").strip().lower()
    expected = _TURN_START_ACTORS.get(source)
    if expected is None:
        return None
    actual = (
        str(actor.get("kind") or "").strip().lower(),
        str(actor.get("origin") or "").strip().lower(),
    )
    if actual != expected:
        return None
    if source in _TURN_START_PROJECTION_SOURCES or source == "goal_continuation":
        projected = (
            metadata.get("is_meta") is True
            and metadata.get("visibility") == "model_context"
            and metadata.get("user_visible_projection") is False
        )
        evidence = (
            isinstance(metadata.get(source), dict)
            or metadata.get("restart_continuation") is True
            or isinstance(metadata.get("restart_recovery_actor"), dict)
            or metadata.get("goal_continuation") is True
            or isinstance(metadata.get("goal_continue"), dict)
            or metadata.get("exclude_from_compaction_original_user_prompt") is True
        )
        if not (projected or evidence):
            return None
    return source
