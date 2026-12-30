"""Subagent surface — typed workers on durable child sessions.

Claude Code parity, mapped onto KAIT's own runtime:

    Agent(...)                    action=spawn      (foreground or background)
    SendMessage(to=agent_id)      action=resume     (alias: message)
    ListAgents / TaskOutput       action=status / action=result
    TaskStop                      action=cancel

A worker is a child ``ChatSession`` of the *calling* AI plus one ``ExecutionState``
per turn. It runs through the normal execution backend/runner and journals into
the canonical transcript, so it survives restarts, can be inspected, resumed,
and cancelled through the same owners a human turn uses. What makes it a worker
is the server-owned ``SubagentWorkerContract`` (system prompt, tool narrowing,
model/effort/max_turns, depth) written into the execution's server-owned
pipeline state at spawn and restored by the runtime.

Boundary against ``ai_network`` (do not blur these):

    ai_network  identity-bearing delegation to *another* AIInstance with a
                ticket that outlives the turn and obligations that gate
                finalization.
    subagent    the *same* AI running a bounded worker turn in its own child
                session. No AIInstance, no ticket, no obligation.

Owner gates (``ProcessorAgentProfile`` at ``ProcessorUnit.config["agents"]``):

    enabled                   this surface is on
    allowed_fork_agents       which types may be spawned
    max_depth                 nesting depth (default 3)
    max_concurrent_workers    active workers per user (default 20)
    allow_inline_definitions  whether spawn may carry an inline definition
    default_background        spawn runs detached unless the call says otherwise
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.agents.contracts import (
    AgentTypeDefinition,
    AgentTypeFrontmatter,
    AgentTypeSourceKind,
    DEFAULT_MAX_AGENT_TYPE_BODY_CHARS,
    ProcessorAgentProfile,
    normalize_agent_type_name,
)
from kait_os_main.core.agents.file_sources import load_agent_body, load_agent_definitions
from kait_os_main.core.agents.resolver import (
    AgentTypeResolutionResult,
    ForkAgentResolutionError,
    resolve_agent_types,
    resolve_fork_agent,
)
from kait_os_main.services.execution import subagent_worker_service as workers
from kait_os_main.tools.handlers.agent.uuid_utils import parse_uuid_optional

logger = logging.getLogger(__name__)

_ACTIONS = ("list", "spawn", "status", "result", "resume", "message", "cancel")
_WORKER_ACTIONS = ("status", "result", "resume", "message", "cancel")

_ENABLE_HINT = (
    "Owner action required: set config.agents.enabled = true and approve at least one type in "
    "config.agents.allowed_fork_agents."
)
_APPROVE_HINT = (
    "Types were discovered but none are approved. Add them to config.agents.allowed_fork_agents."
)
_INLINE_HINT = "Owner action required: set config.agents.allow_inline_definitions = true."


def _error(
    message: str,
    error_code: str,
    *,
    hint: str | None = None,
    details: Any = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": error_code, "message": message}
    if hint:
        error["hint"] = hint
    if details is not None:
        error["details"] = details
    return {"success": False, "error": error}


def _worker_error(exc: workers.SubagentWorkerError) -> dict[str, Any]:
    return _error(str(exc), exc.error_code, hint=exc.hint, details=exc.details)


def _request_metadata(context: dict[str, Any]) -> dict[str, Any]:
    metadata = context.get("request_metadata")
    return dict(metadata) if isinstance(metadata, dict) else {}


def _processor_config(context: dict[str, Any]) -> Mapping[str, Any] | None:
    """Locate the ProcessorUnit config carrying the owner's approval.

    Reads the processor object as a fallback because not every execution path
    populates ``processor_config`` in the handler context.
    """
    config = context.get("processor_config")
    if isinstance(config, Mapping):
        return config
    candidate = getattr(context.get("processor"), "config", None)
    return candidate if isinstance(candidate, Mapping) else None


def _validation_message(exc: ValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return str(exc)
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc") or ()) or "agents"
    return f"{location}: {first.get('msg')}"


async def _registry(context: dict[str, Any]) -> AgentTypeResolutionResult:
    metadata = _request_metadata(context)
    # Discovery walks the filesystem; keep it off the event loop.
    return await asyncio.to_thread(
        lambda: resolve_agent_types(load_agent_definitions(metadata=metadata))
    )


def _coerce_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return default


def _coerce_wait_seconds(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return min(seconds, workers.MAX_FOREGROUND_WAIT_SECONDS)


# ---------------------------------------------------------------------------
# Caller context (verified provenance only; owner: subagent_worker_service)
# ---------------------------------------------------------------------------


def _trusted_processor_id(context: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """The caller's ProcessorUnit id from runtime-owned context keys only.

    The recursion tool batch (tool_handler_batch_execution) hands handlers the
    executing ``processor`` object and its config, not a flat ``processor_id``;
    other paths set only the flat key. Every source that is present must name
    the same processor - a disagreement is refused, never resolved by picking
    one. Tool arguments are never a source.
    """
    sources: dict[str, str] = {}
    for key in ("processor_id", "current_processor_id"):
        value = str(context.get(key) or "").strip()
        if value:
            sources[key] = value
    object_id = str(getattr(context.get("processor"), "processor_id", None) or "").strip()
    if object_id:
        sources["processor"] = object_id
    if len(set(sources.values())) > 1:
        return None, _error(
            "Caller processor identity disagrees across runtime context sources",
            "subagent_caller_processor_conflict",
            details={"sources": sorted(sources)},
        )
    return (next(iter(sources.values())) if sources else None), None


def _resolve_caller(
    context: dict[str, Any],
    *,
    require_processor: bool = False,
) -> workers.WorkerCallerContext | dict[str, Any]:
    """Build the verified caller identity or a structured refusal.

    ``require_processor``: a new worker turn is scoped to the caller's exact
    processor node; without that identity the turn could only fail later as
    ``subagent_worker_processor_unbound``, so it is refused before anything
    durable is created.
    """
    processor_id, refusal = _trusted_processor_id(context)
    if refusal is not None:
        return refusal
    resolved = {**context, "processor_id": processor_id} if processor_id else context
    try:
        caller = workers.resolve_worker_caller(resolved)
    except workers.SubagentWorkerError as exc:
        return _worker_error(exc)
    # After the owner's provenance checks, so their refusals keep precedence.
    if require_processor and not caller.processor_id:
        return _error(
            "A new worker turn needs the caller's processor identity; this runtime context carries none",
            "subagent_worker_processor_unbound",
        )
    return caller


def _parent_tool_names(context: dict[str, Any]) -> list[str]:
    return workers.resolve_parent_tool_names(context)


def _connector_action_resolver(context: dict[str, Any]):
    """Read-only declared-action lookup bound to this turn's authenticated context."""
    from kait_os_main.tools.handlers.ai_builder.toolsmith.connector_tools import resolve_declared_connector_actions

    async def _resolve(connector_id: str) -> dict[str, Any]:
        return await resolve_declared_connector_actions(context, connector_id)

    return _resolve


# ---------------------------------------------------------------------------
# Facade
# ---------------------------------------------------------------------------


async def subagent(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Action facade for the worker surface."""
    action = str(params.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        return _error(
            f"Unsupported action: {action or '(missing)'}. Expected one of {', '.join(_ACTIONS)}.",
            "subagent_unsupported_action",
        )

    try:
        profile = ProcessorAgentProfile.from_processor_config(_processor_config(context))
    except ValidationError as exc:
        # Reported separately from "disabled" on purpose: a typo in the config
        # must not read as an opt-out.
        return _error(
            f"Processor agent profile is invalid: {_validation_message(exc)}",
            "subagent_profile_invalid",
        )

    if not profile.enabled:
        return _error(
            "Subagent surface is not enabled on this processor",
            "subagent_disabled",
            hint=_ENABLE_HINT,
        )

    if action == "list":
        registry = await _registry(context)
        return _list(registry, profile)
    if action == "spawn":
        registry = await _registry(context)
        return await _spawn(params, context, registry=registry, profile=profile)
    return await _worker_action(action, params, context, profile=profile)


def _list(registry: AgentTypeResolutionResult, profile: ProcessorAgentProfile) -> dict[str, Any]:
    """Catalog of types this processor may actually spawn (never the body)."""
    approved: list[dict[str, Any]] = []
    for name, definition in registry.agents.items():
        try:
            resolve_fork_agent(
                agent_name=name,
                registry=registry,
                allowed_fork_agents=profile.allowed_fork_agents,
            )
        except ForkAgentResolutionError:
            continue
        approved.append(
            {
                **definition.catalog_entry(),
                "source_kind": str(definition.source_kind),
                "tools": definition.declared_tools if not definition.inherits_parent_tools else [],
                "capabilities": definition.capability_entry(),
            }
        )

    metadata: dict[str, Any] = {
        "discovered": len(registry.agents),
        "approved": len(approved),
        "conflicts": [conflict.name for conflict in registry.conflicts],
        "rejected_sources": [rejection.source_kind for rejection in registry.rejected],
        "limits": {
            "max_depth": profile.max_depth,
            "max_concurrent_workers": profile.max_concurrent_workers,
            "allow_inline_definitions": profile.allow_inline_definitions,
            "default_background": profile.default_background,
        },
    }
    if not approved and registry.agents:
        metadata["hint"] = _APPROVE_HINT

    return {
        "success": True,
        "action": "list",
        "subagent_types": approved,
        # Actionable policy belongs in the public payload: compact rendering
        # intentionally omits generic metadata, including the legacy copy below.
        "allow_inline_definitions": profile.allow_inline_definitions,
        "metadata": metadata,
    }


# ---------------------------------------------------------------------------
# spawn
# ---------------------------------------------------------------------------


def _inline_definition(raw: Any, *, profile: ProcessorAgentProfile) -> AgentTypeDefinition | dict[str, Any]:
    """Build a session-scoped definition from ``params.definition`` (``--agents`` parity)."""
    if not profile.allow_inline_definitions:
        return _error(
            "Inline subagent definitions are not enabled on this processor",
            "subagent_inline_definitions_disabled",
            hint=_INLINE_HINT,
        )
    if not isinstance(raw, Mapping):
        return _error("definition must be an object", "subagent_definition_invalid")
    data = dict(raw)
    body = str(data.pop("prompt", "") or data.pop("system_prompt", "") or "").strip()
    if not body:
        return _error("definition.prompt (the worker system prompt) is required", "subagent_definition_invalid")
    if len(body) > DEFAULT_MAX_AGENT_TYPE_BODY_CHARS:
        return _error("definition.prompt exceeds the agent type body limit", "subagent_definition_invalid")
    try:
        frontmatter = AgentTypeFrontmatter.from_raw(data)
        name = normalize_agent_type_name(frontmatter.name or data.get("name") or "inline")
        definition = AgentTypeDefinition.from_frontmatter(
            name=name,
            frontmatter=frontmatter,
            source_kind=AgentTypeSourceKind.INLINE,
            source_ref="inline",
            body=body,
        )
    except (ValidationError, ValueError) as exc:
        return _error(f"definition is invalid: {exc}", "subagent_definition_invalid")
    if not definition.description:
        definition = definition.model_copy(update={"description": f"inline worker '{definition.name}'"})
    return definition


async def _spawn(
    params: dict[str, Any],
    context: dict[str, Any],
    *,
    registry: AgentTypeResolutionResult,
    profile: ProcessorAgentProfile,
) -> dict[str, Any]:
    prompt = str(params.get("prompt") or "").strip()
    if not prompt:
        return _error("spawn requires a prompt", "subagent_prompt_required")

    inline_raw = params.get("definition")
    subagent_type = str(params.get("subagent_type") or "").strip()
    if inline_raw is not None:
        resolved = _inline_definition(inline_raw, profile=profile)
        if isinstance(resolved, dict):
            return resolved
        definition = resolved
        system_prompt = str(definition.body or "")
    else:
        if not subagent_type:
            return _error("spawn requires subagent_type (or an inline definition)", "subagent_type_required")
        try:
            definition = resolve_fork_agent(
                agent_name=subagent_type,
                registry=registry,
                allowed_fork_agents=profile.allowed_fork_agents,
            )
        except ForkAgentResolutionError as exc:
            return _error(str(exc), getattr(exc, "error_code", "fork_agent_resolution_error"))
        try:
            system_prompt = await asyncio.to_thread(load_agent_body, definition)
        except (OSError, ValueError) as exc:
            return _error(f"Could not load agent type body: {exc}", "fork_run_failed")
    if not str(system_prompt or "").strip():
        return _error(f"Agent type '{definition.name}' has an empty system prompt", "fork_run_failed")

    caller = _resolve_caller(context, require_processor=True)
    if isinstance(caller, dict):
        return caller
    db = context.get("db")
    if db is None:
        return _error("Spawning a subagent requires a database session", "subagent_db_required")

    background = _coerce_bool(
        params.get("background"),
        definition.background if definition.background is not None else profile.default_background,
    )
    fork_context = _coerce_bool(params.get("fork_context"), definition.fork_context)
    wait_seconds = _coerce_wait_seconds(params.get("wait_timeout_seconds"))
    isolation = str(params.get("isolation") or "").strip().lower() or None
    if isolation not in (None, "worktree"):
        return _error(f"Unsupported isolation: {isolation!r} (expected 'worktree')", "subagent_isolation_unsupported")

    try:
        receipt = await workers.spawn_worker(
            db,
            caller=caller,
            definition=definition,
            system_prompt=system_prompt,
            prompt=prompt,
            parent_tool_names=_parent_tool_names(context),
            background=background,
            fork_context=fork_context,
            max_depth=profile.max_depth,
            max_concurrent_workers=profile.max_concurrent_workers,
            request_metadata=_request_metadata(context),
            processor_config=dict(_processor_config(context) or {}),
            resolve_connector_actions=_connector_action_resolver(context),
            isolation=isolation,
        )
    except workers.SubagentWorkerError as exc:
        return _worker_error(exc)

    if background:
        return workers.build_worker_background_ack(receipt, action="spawn")
    return await _await_foreground(receipt, action="spawn", wait_seconds=wait_seconds, caller=caller)


async def _await_foreground(
    receipt: workers.WorkerTurnReceipt,
    *,
    action: str,
    wait_seconds: float | None,
    caller: workers.WorkerCallerContext,
) -> dict[str, Any]:
    timeout = wait_seconds if wait_seconds is not None else workers.DEFAULT_FOREGROUND_WAIT_SECONDS
    state = await workers.wait_for_worker_terminal(receipt.execution_id, timeout_seconds=timeout)
    if state is not None and workers.describe_execution_outcome(state)["terminal"]:
        view = workers.WorkerView.for_turn(receipt=receipt, caller=caller, state=state)
        return _result_payload(view, action=action, receipt=receipt)

    # The worker keeps running; the parent must not block forever on one tool
    # call. Flip the turn to background so its terminal fact reaches the parent.
    # If the flip reports "already terminal" the worker finished in the gap:
    # return its result now instead of a background promise nobody settles.
    flipped = await workers.mark_worker_turn_background(receipt.execution_id)
    if not flipped:
        settled = await workers.wait_for_worker_terminal(receipt.execution_id, timeout_seconds=0)
        if settled is not None and workers.describe_execution_outcome(settled)["terminal"]:
            view = workers.WorkerView.for_turn(receipt=receipt, caller=caller, state=settled)
            return _result_payload(view, action=action, receipt=receipt)
        return _error(
            "Worker turn could not be moved to the background and is not terminal",
            "subagent_worker_background_flip_failed",
            details={"worker_id": str(receipt.worker_id), "execution_id": str(receipt.execution_id)},
        )
    ack = workers.build_worker_background_ack(receipt, action=action)
    ack["message"] = (
        f"Foreground wait of {int(timeout)}s elapsed; the worker keeps running in the background. "
        "Its terminal result arrives as a tool_background_task journal fact."
    )
    ack["wait_observation"] = {"timeout_seconds": timeout, "timed_out": True}
    return ack


def _result_payload(
    view: workers.WorkerView,
    *,
    action: str,
    receipt: workers.WorkerTurnReceipt | None = None,
) -> dict[str, Any]:
    summary = workers.describe_worker_result(view)
    if receipt is not None:
        summary["subagent_type"] = receipt.contract.agent_type
        summary["depth"] = receipt.contract.depth
        summary["turns"] = max(int(summary.get("turns") or 0), 1)
    status = summary["status"]
    content = summary.pop("content", None)
    payload: dict[str, Any] = {
        "success": status != workers.WORKER_STATUS_FAILED,
        "action": action,
        "worker_id": summary["worker_id"],
        "execution_id": summary["execution_id"],
        "subagent_type": summary.get("subagent_type"),
        "status": status,
        "result_ready": summary["result_ready"],
        # The worker's final output is the whole return value. Its intermediate
        # reasoning and tool traffic stayed in its own child session.
        "content": content,
        "metadata": {
            "worker_id": summary["worker_id"],
            "status": status,
            "execution_status": summary.get("execution_status"),
            "reason": summary.get("reason"),
            "turns": summary.get("turns"),
            "depth": summary.get("depth"),
            "output_chars": len(content or ""),
        },
    }
    if status == workers.WORKER_STATUS_FAILED:
        payload["error"] = {
            "code": "subagent_worker_failed",
            "message": summary.get("reason") or "Subagent worker failed",
        }
    elif status in {workers.WORKER_STATUS_PARTIAL, workers.WORKER_STATUS_CANCELLED, workers.WORKER_STATUS_TIMEOUT}:
        payload["metadata"]["partial"] = True
        payload["note"] = (
            f"Worker ended with status '{status}' ({summary.get('reason') or 'no reason'}); "
            "content is the persisted partial output, not a completed answer."
        )
    return payload


# ---------------------------------------------------------------------------
# status / result / resume / cancel
# ---------------------------------------------------------------------------


async def _worker_action(
    action: str,
    params: dict[str, Any],
    context: dict[str, Any],
    *,
    profile: ProcessorAgentProfile,
) -> dict[str, Any]:
    worker_id = parse_uuid_optional(params.get("worker_id"))
    if worker_id is None:
        return _error(f"{action} requires worker_id", "subagent_worker_id_required")
    # resume/message can start a new turn scoped to the caller's processor node.
    caller = _resolve_caller(context, require_processor=action in {"resume", "message"})
    if isinstance(caller, dict):
        return caller
    db = context.get("db")
    if db is None:
        return _error("Worker actions require a database session", "subagent_db_required")

    try:
        if action == "status":
            view = await workers.load_worker(db, worker_id=worker_id, caller=caller)
            return {"success": True, "action": "status", **workers.describe_worker(view)}

        if action == "result":
            view = await workers.load_worker(db, worker_id=worker_id, caller=caller)
            wait = _coerce_bool(params.get("wait"), False)
            latest = view.latest_execution
            if wait and latest is not None and not workers.describe_execution_outcome(latest)["terminal"]:
                timeout = _coerce_wait_seconds(params.get("wait_timeout_seconds"))
                timeout = timeout if timeout is not None else workers.DEFAULT_FOREGROUND_WAIT_SECONDS
                state = await workers.wait_for_worker_terminal(
                    UUID(str(latest.execution_id)),
                    timeout_seconds=timeout,
                )
                if state is not None:
                    view.executions[-1] = state
            summary = workers.describe_worker_result(view)
            if not summary["result_ready"]:
                return {
                    **_error(
                        f"Worker result is not ready (status: {summary['status']})",
                        "subagent_result_not_ready",
                        hint="Call again with wait=true, or wait for the tool_background_task fact.",
                    ),
                    "action": "result",
                    "worker_id": summary["worker_id"],
                    "status": summary["status"],
                    "result_ready": False,
                }
            return _result_payload(view, action="result")

        if action in {"resume", "message"}:
            prompt = str(params.get("prompt") or "").strip()
            if not prompt:
                return _error(f"{action} requires a prompt", "subagent_prompt_required")
            background = _coerce_bool(params.get("background"), profile.default_background)
            if action == "message":
                # SendMessage parity: a running worker is steered through the
                # durable pending-input wake; an idle one gets a new turn.
                delivered = await workers.message_worker(
                    db,
                    caller=caller,
                    worker_id=worker_id,
                    prompt=prompt,
                    background=background,
                    parent_tool_names=_parent_tool_names(context),
                )
                if delivered["delivery"] == "steered":
                    return {
                        "success": True,
                        "action": "message",
                        "delivery": "steered",
                        "worker_id": delivered["worker_id"],
                        "execution_id": delivered["execution_id"],
                        "status": delivered["status"],
                        "pending_count": delivered["pending_count"],
                        "note": "Delivered to the worker's running turn as pending input; its result follows on that turn.",
                    }
                receipt = delivered["receipt"]
            else:
                receipt = await workers.resume_worker(
                    db,
                    caller=caller,
                    worker_id=worker_id,
                    prompt=prompt,
                    background=background,
                    parent_tool_names=_parent_tool_names(context),
                )
            if background:
                return workers.build_worker_background_ack(receipt, action="resume")
            return await _await_foreground(
                receipt,
                action="resume",
                wait_seconds=_coerce_wait_seconds(params.get("wait_timeout_seconds")),
                caller=caller,
            )

        if action == "cancel":
            outcome = await workers.cancel_worker(db, caller=caller, worker_id=worker_id)
            return {"success": True, "action": "cancel", **outcome}
    except workers.SubagentWorkerError as exc:
        return _worker_error(exc)

    return _error(f"Unsupported action: {action}", "subagent_unsupported_action")
