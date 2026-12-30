from __future__ import annotations

from typing import Any

from kait_os_main.core.common.message_actor import get_actor_metadata, with_actor_metadata


def canonical_execution_source(value: Any) -> str:
    """Normalize execution input source for diagnostics/routing.

    Missing source is not a valid persisted execution classification; use
    ``human_input`` as the conservative default because DB ``user_id`` still
    owns the account authority.
    """

    source = str(value or "").strip()
    return source or "human_input"


def _execution_source_to_actor_origin(value: Any) -> str:
    source = canonical_execution_source(value).lower()
    if source in {"human_input", "delegate_callback", "worker_fact_terminal_parent_continuation", "shell_background_task_terminal_continuation", "tool_background_task_terminal_continuation", "trigger_input", "ai_output", "tool_output", "supervisor_injection"}:
        return source
    if source in {"trigger", "schedule_trigger", "event_bus_trigger", "webhook_trigger", "api_trigger"}:
        return "trigger_input"
    if source in {"agent_delegate_tool", "worker_fact", "worker_fact_terminal_parent_continuation"}:
        return "delegate_callback"
    if source in {"goal_continuation", "goal_finalization_gate", "goal_continue", "restart_continuation"}:
        return "supervisor_injection"
    if source in {"tool", "tool_result", "tool_output", "shell_background_task_terminal_continuation", "tool_background_task_terminal_continuation"}:
        return "tool_output"
    return "human_input"


def ensure_execution_identity_metadata(
    input_data: dict[str, Any] | None,
    *,
    user_id: Any,
    ai_instance_id: Any = None,
    origin: str = "human_input",
    actor_kind: str = "owner_user",
) -> dict[str, Any]:
    """Return execution input_data with durable owner identity projection.

    ExecutionState.user_id is the DB owner authority. This helper mirrors that
    authority into input_data.metadata.user_id while preserving metadata.actor
    as the request sender SSOT. Owner-user actors are completed from the DB
    owner; resident_ai/external_user actors keep their sender id. It also
    guarantees a non-empty top-level ``source`` classification for later
    diagnostics/watchdogs.
    """

    next_input: dict[str, Any] = dict(input_data) if isinstance(input_data, dict) else {}
    next_metadata: dict[str, Any] = dict(next_input.get("metadata")) if isinstance(next_input.get("metadata"), dict) else {}
    source = canonical_execution_source(next_input.get("source") or next_metadata.get("source") or origin)
    next_input["source"] = source
    next_metadata["source"] = source
    user_text = str(user_id) if user_id not in (None, "") else ""

    if user_text:
        next_metadata["user_id"] = user_text
        actor = next_metadata.get("actor") if isinstance(next_metadata.get("actor"), dict) else None
        normalized_actor = get_actor_metadata({"actor": actor}) if isinstance(actor, dict) else None
        actor_kind_value = str((normalized_actor or {}).get("kind") or "").strip()
        is_delegate_request = source == "agent_delegate_tool" or isinstance(next_metadata.get("delegation"), dict)
        is_worker_fact_continuation = source in {"worker_fact", "worker_fact_terminal_parent_continuation"}
        is_tool_result_continuation = source in {"shell_background_task_terminal_continuation", "tool_background_task_terminal_continuation"}
        is_restart_continuation = source == "restart_continuation"
        if is_worker_fact_continuation and actor_kind_value == "worker_fact":
            worker_fact_meta = next_metadata.get("worker_fact_terminal_parent_continuation")
            worker_fact_dict = worker_fact_meta if isinstance(worker_fact_meta, dict) else {}
            worker_actor = dict(actor) if isinstance(actor, dict) else {}
            worker_actor["kind"] = "worker_fact"
            worker_actor["origin"] = _execution_source_to_actor_origin(source)
            worker_actor["account_id"] = user_text
            worker_actor["id"] = str(worker_fact_dict.get("ticket_id") or worker_actor.get("id") or user_text)
            worker_actor["name"] = str(worker_actor.get("name") or "ai_network worker_fact")
            next_metadata["actor"] = worker_actor
        elif is_restart_continuation:
            restart_actor = dict(actor) if isinstance(actor, dict) else {}
            restart_actor["kind"] = "owner_user"
            restart_actor["origin"] = "supervisor_injection"
            restart_actor["account_id"] = user_text
            restart_actor["id"] = user_text
            restart_actor.pop("name", None)
            next_metadata["actor"] = restart_actor
        elif actor_kind_value not in {"external_user", "resident_ai", "worker_fact", "tool_result"} and not is_delegate_request:
            owner_actor = dict(actor) if isinstance(actor, dict) else {}
            if is_worker_fact_continuation:
                worker_fact_meta = next_metadata.get("worker_fact_terminal_parent_continuation")
                worker_fact_dict = worker_fact_meta if isinstance(worker_fact_meta, dict) else {}
                owner_actor["kind"] = "worker_fact"
                owner_actor["name"] = str(owner_actor.get("name") or "ai_network worker_fact")
                owner_actor["id"] = str(worker_fact_dict.get("ticket_id") or user_text)
            elif is_tool_result_continuation:
                tool_task_meta = next_metadata.get("shell_background_task_terminal_continuation") or next_metadata.get("tool_background_task_terminal_continuation")
                tool_task_dict = tool_task_meta if isinstance(tool_task_meta, dict) else {}
                owner_actor["kind"] = "tool_result"
                owner_actor["name"] = str(owner_actor.get("name") or tool_task_dict.get("tool_name") or "background tool task")
                owner_actor["id"] = str(tool_task_dict.get("tool_task_id") or tool_task_dict.get("command_id") or tool_task_dict.get("job_id") or user_text)
            else:
                owner_actor["kind"] = "owner_user" if not str(owner_actor.get("kind") or "").strip() else str(owner_actor.get("kind"))
                owner_actor["id"] = user_text
            owner_actor["origin"] = _execution_source_to_actor_origin(source)
            owner_actor["account_id"] = user_text
            next_metadata["actor"] = owner_actor

    normalized = with_actor_metadata(
        next_metadata,
        sender_type="user",
        sender_id=user_text or None,
        ai_instance_id=ai_instance_id,
    )
    if user_text:
        normalized.setdefault("user_id", user_text)
    normalized.setdefault("source", source)
    next_input["metadata"] = normalized
    return next_input


def execution_identity_projection_complete(input_data: dict[str, Any] | None, *, user_id: Any) -> bool:
    if not isinstance(input_data, dict):
        return False
    if not canonical_execution_source(input_data.get("source")):
        return False
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return False
    expected = str(user_id) if user_id not in (None, "") else ""
    if not expected:
        return False
    actor = get_actor_metadata(metadata)
    if not isinstance(actor, dict):
        return False
    if str(metadata.get("user_id") or "") != expected:
        return False
    kind = str(actor.get("kind") or "")
    if kind == "external_user":
        return bool(actor.get("id") or actor.get("account_id"))
    if kind in {"owner_user", "resident_ai", "worker_fact", "tool_result"}:
        return str(actor.get("account_id") or "") == expected
    return bool(canonical_execution_source(metadata.get("source") or input_data.get("source")))
