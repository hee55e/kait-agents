"""Subagent worker lifecycle on the durable execution runtime.

One worker == one child ``ChatSession`` owned by the calling user/AI, bound to
the parent session that spawned it. Every worker turn (spawn or resume) is an
ordinary ``ExecutionState`` on that child session, enqueued through the same
backend as a human turn, executed by the same runner, and journaled into the
same canonical transcript. Nothing here runs a model inline.

Handle identity and authority:

    worker_id            == child session_id
    owner                == (user_id, ai_instance_id) of the child session
    binding              == contract.parent_session_id of the first execution
    current turn         == latest ExecutionState on the child session

A caller may address a worker only when all three match its own verified
context. Status/result are *derived* from ExecutionState + final_output; the
service never keeps its own copy of the truth.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import and_, func, select

from kait_os_main.core.agents.contracts import AgentTypeDefinition
from kait_os_main.core.agents.worker_contract import (
    SUBAGENT_FORK_SNAPSHOT_INPUT_KEY,
    SUBAGENT_ROOT_SESSION_INPUT_KEY,
    SUBAGENT_TOOL_NAME,
    SUBAGENT_WORKER_EXECUTION_SOURCE,
    SUBAGENT_WORKER_PIPELINE_KEY,
    TOOL_NARROWING_OWNER,
    WORKER_TURN_KIND_RESUME,
    WORKER_TURN_KIND_SPAWN,
    SubagentWorkerContract,
    SubagentWorkerContractError,
    embed_worker_contract,
    extract_worker_contract_from_input_data,
)
from kait_os_main.core.common.message_actor import with_actor_metadata
from kait_os_main.core.execution.identity_invariants import ensure_execution_identity_metadata
from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.core.execution.tool_background_task_contract import build_tool_background_task_ack
from kait_os_main.core.execution.tool_exposure_narrowing import (
    ToolExposureNarrowing,
    narrow_tool_names,
    resolve_tool_exposure_narrowing,
)
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models import database as db_runtime
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.execution_cancel_request import (
    CANCEL_OUTCOME_NOT_CANCELLABLE,
    CANCEL_OUTCOME_NOT_FOUND,
    request_execution_cancel,
)
from kait_os_main.services.execution.liveness_policy import (
    ACTIVE_EXECUTION_STATUSES,
    is_explicit_user_stop,
    is_owner_explicit_stop,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import (
    derive_pipeline_interrupted_reason,
    is_terminal_execution_status,
)
from kait_os_main.services.execution.session_continuation_admission import lock_session_continuation_scope
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableAdmissionBlockedError,
    assert_session_runnable_rollout_available,
)
from kait_os_main.tools.allowed_tools import (
    is_tool_name_allowed,
    normalize_allowed_tool_names,
    resolve_effective_allowed_tool_names,
)
from kait_os_main.tools.handlers.agent.uuid_utils import parse_uuid_optional

logger = logging.getLogger(__name__)

WORKER_STATUS_PENDING: Final[str] = "pending"
WORKER_STATUS_RUNNING: Final[str] = "running"
WORKER_STATUS_COMPLETED: Final[str] = "completed"
WORKER_STATUS_PARTIAL: Final[str] = "partial"
WORKER_STATUS_CANCELLED: Final[str] = "cancelled"
WORKER_STATUS_FAILED: Final[str] = "failed"
WORKER_STATUS_TIMEOUT: Final[str] = "timeout"

WORKER_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {
        WORKER_STATUS_COMPLETED,
        WORKER_STATUS_PARTIAL,
        WORKER_STATUS_CANCELLED,
        WORKER_STATUS_FAILED,
        WORKER_STATUS_TIMEOUT,
    }
)

DEFAULT_FOREGROUND_WAIT_SECONDS: Final[float] = 600.0
MAX_FOREGROUND_WAIT_SECONDS: Final[float] = 3600.0
WORKER_POLL_INTERVAL_SECONDS: Final[float] = 0.5
WORKER_SESSION_NAME_PREFIX: Final[str] = "subagent"
# System cancel vocabulary (core/common/interrupted_policy.CANCEL_REASONS) that
# is NOT an explicit user stop (liveness_policy._EXPLICIT_USER_STOP_REASONS).
SUBAGENT_CANCEL_REASON: Final[str] = "cancelled"
SUBAGENT_WORKER_MESSAGE_SOURCE: Final[str] = "subagent_worker_message"


class SubagentWorkerError(RuntimeError):
    """Structured failure with a stable ``error_code`` for the tool surface."""

    def __init__(self, message: str, *, error_code: str, hint: str | None = None, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.hint = hint
        self.details = details


@dataclass(frozen=True)
class WorkerCallerContext:
    """Verified identity of the AI turn that addresses a worker."""

    user_id: UUID
    ai_instance_id: UUID
    session_id: UUID
    execution_id: UUID
    tool_call_id: str | None = None
    processor_id: str | None = None
    # Exact graph node of the calling processor occurrence (runtime-owned).
    node_id: str | None = None
    # Depth of the *caller*: 0 for a top-level conversation, N for a worker.
    depth: int = 0
    # Root conversation of the worker tree; None means the caller is the root.
    root_session_id: UUID | None = None
    # Session chain above the caller (root -> ... -> caller's own parent).
    ancestor_session_ids: tuple[str, ...] = ()
    # Limits frozen on the caller's own contract (worker callers). A nested
    # spawn may only tighten them, never reset to the processor profile.
    max_depth: int | None = None
    max_concurrent_workers: int | None = None
    # The caller's OWN frozen contract when the caller is a worker (server-owned
    # provenance from pipeline state, never from request metadata). Every
    # restriction on it (permission mode, hooks, memory, connector scopes,
    # worktree) is a ceiling for whatever this caller spawns or resumes.
    contract: SubagentWorkerContract | None = None

    @property
    def effective_root_session_id(self) -> UUID:
        return self.root_session_id or self.session_id

    @property
    def child_ancestor_session_ids(self) -> list[str]:
        """Ancestor chain a worker spawned by this caller must inherit."""
        chain = [item for item in self.ancestor_session_ids if item != str(self.session_id)]
        return [*chain, str(self.session_id)]


@dataclass(frozen=True)
class WorkerTurnReceipt:
    worker_id: UUID
    execution_id: UUID
    contract: SubagentWorkerContract


@dataclass
class WorkerView:
    session: ChatSession
    executions: list[ExecutionState] = field(default_factory=list)

    @property
    def worker_id(self) -> UUID:
        return UUID(str(self.session.session_id))

    @property
    def spawn_execution(self) -> ExecutionState | None:
        return self.executions[0] if self.executions else None

    @property
    def latest_execution(self) -> ExecutionState | None:
        return self.executions[-1] if self.executions else None

    @property
    def contract(self) -> SubagentWorkerContract | None:
        spawn = self.spawn_execution
        if spawn is None:
            return None
        return extract_worker_contract_from_input_data(getattr(spawn, "input_data", None))

    @property
    def latest_contract(self) -> SubagentWorkerContract | None:
        latest = self.latest_execution
        if latest is None:
            return None
        return extract_worker_contract_from_input_data(getattr(latest, "input_data", None))

    @classmethod
    def for_turn(cls, *, receipt: "WorkerTurnReceipt", caller: "WorkerCallerContext", state: Any) -> "WorkerView":
        """A single-turn view for a receipt the caller just produced (foreground wait)."""
        from types import SimpleNamespace

        session = SimpleNamespace(
            session_id=receipt.worker_id,
            user_id=caller.user_id,
            ai_instance_id=caller.ai_instance_id,
            created_at=None,
        )
        input_data = getattr(state, "input_data", None)
        if not isinstance(input_data, Mapping) or extract_worker_contract_from_input_data(input_data) is None:
            state = SimpleNamespace(
                execution_id=getattr(state, "execution_id", receipt.execution_id),
                status=getattr(state, "status", None),
                error_info=getattr(state, "error_info", None),
                final_output=getattr(state, "final_output", None),
                updated_at=getattr(state, "updated_at", None),
                input_data=embed_worker_contract({}, receipt.contract),
            )
        return cls(session=session, executions=[state])

    @property
    def turns(self) -> int:
        return len(self.executions)


# ---------------------------------------------------------------------------
# Caller resolution (verified provenance only)
# ---------------------------------------------------------------------------


def _caller_worker_contract(context: Mapping[str, Any]) -> SubagentWorkerContract | None:
    payload = context.get(SUBAGENT_WORKER_PIPELINE_KEY)
    if payload is None:
        return None
    if isinstance(payload, SubagentWorkerContract):
        return payload
    try:
        return SubagentWorkerContract.model_validate(payload)
    except Exception as exc:
        raise SubagentWorkerError(
            f"Caller worker contract is invalid: {exc}",
            error_code="subagent_worker_contract_invalid",
        ) from exc


def resolve_worker_caller(context: Mapping[str, Any]) -> WorkerCallerContext:
    """Build the verified caller identity from the handler context.

    Every field comes from runtime-owned context keys (tool context / handler
    extras), never from tool arguments. A worker caller carries its own
    server-owned contract, which is where its depth comes from.
    """
    caller_ai_id = parse_uuid_optional(context.get("current_ai_id") or context.get("ai_instance_id"))
    if caller_ai_id is None:
        raise SubagentWorkerError(
            "Subagent workers require verified caller AI provenance in current_ai_id",
            error_code="subagent_caller_provenance_required",
        )
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        user_obj = context.get("current_user") or context.get("user")
        user_id = parse_uuid_optional(getattr(user_obj, "user_id", None) or getattr(user_obj, "id", None))
    if user_id is None:
        raise SubagentWorkerError(
            "Subagent workers require a verified user identity",
            error_code="subagent_user_provenance_required",
        )
    session_id = parse_uuid_optional(context.get("session_id"))
    execution_id = parse_uuid_optional(context.get("execution_id"))
    if session_id is None or execution_id is None:
        raise SubagentWorkerError(
            "Subagent workers must be spawned from a durable execution (session_id and execution_id are required)",
            error_code="subagent_parent_execution_required",
        )
    caller_contract = _caller_worker_contract(context)
    tool_call_id = context.get("tool_call_id")
    processor_id = context.get("processor_id") or context.get("current_processor_id")
    return WorkerCallerContext(
        user_id=user_id,
        ai_instance_id=caller_ai_id,
        session_id=session_id,
        execution_id=execution_id,
        tool_call_id=str(tool_call_id) if tool_call_id else None,
        processor_id=str(processor_id) if processor_id else None,
        node_id=str(context.get("node_id")).strip() if context.get("node_id") else None,
        depth=caller_contract.depth if caller_contract is not None else 0,
        root_session_id=(
            UUID(caller_contract.effective_root_session_id) if caller_contract is not None else None
        ),
        ancestor_session_ids=(
            tuple(caller_contract.effective_ancestor_session_ids) if caller_contract is not None else ()
        ),
        max_depth=caller_contract.max_depth if caller_contract is not None else None,
        max_concurrent_workers=(
            caller_contract.max_concurrent_workers if caller_contract is not None else None
        ),
        contract=caller_contract,
    )


def resolve_parent_tool_names(context: Mapping[str, Any]) -> list[str]:
    """The caller's effective executable tools; a worker caller is further narrowed."""
    processor = context.get("processor")
    config = context.get("processor_config")
    if not isinstance(config, Mapping):
        candidate = getattr(processor, "config", None)
        config = candidate if isinstance(candidate, Mapping) else None
    names = resolve_effective_allowed_tool_names(
        getattr(processor, "allowed_tools", None),
        dict(config) if isinstance(config, Mapping) else None,
    )
    narrowing = resolve_tool_exposure_narrowing(context, config)
    return narrow_tool_names(names, narrowing)


# ---------------------------------------------------------------------------
# Tool narrowing
# ---------------------------------------------------------------------------


def build_worker_tool_narrowing(
    *,
    parent_tool_names: list[str],
    definition: AgentTypeDefinition,
    allow_nested_spawn: bool,
) -> ToolExposureNarrowing:
    """Intersect the definition's tool policy with what the parent can execute.

    - definition.tools is None -> inherit every parent tool
    - definition.tools is []   -> no executable tool
    - disallowed_tools are subtracted after
    - `subagent` survives only when nesting depth still allows it
    Never grants: a name absent from ``parent_tool_names`` can never appear.
    """
    parent = normalize_allowed_tool_names(parent_tool_names)
    if definition.inherits_parent_tools:
        allowed = list(parent)
    else:
        declared = normalize_allowed_tool_names(definition.declared_tools)
        allowed = [name for name in parent if is_tool_name_allowed(name, declared)]
    disallowed = normalize_allowed_tool_names(definition.disallowed_tools)
    if disallowed:
        allowed = [name for name in allowed if not is_tool_name_allowed(name, disallowed)]
    if not allow_nested_spawn:
        allowed = [name for name in allowed if name != SUBAGENT_TOOL_NAME]
    return ToolExposureNarrowing.build(allowed=allowed, owner=TOOL_NARROWING_OWNER)


async def resolve_worker_connector_scopes(
    definition: AgentTypeDefinition,
    *,
    parent_tool_names: list[str],
    resolve_connector_actions: Any,
) -> list[dict[str, Any]] | None:
    """Turn a definition's `connectors:` into exact (connector, tool, action) scopes.

    Every declared action must be one the connector actually declares (toolsmith
    catalog owner) and the target tool must be executable by the parent now.
    The scope is the intersection; nothing is bound and no credential enters
    the contract. ``None`` (no `connectors:`) leaves tool narrowing as the only
    connector governor.
    """
    if not definition.connectors:
        return None
    if resolve_connector_actions is None:
        raise SubagentWorkerError(
            "Connector scopes cannot be resolved in this context",
            error_code="subagent_connector_scope_unresolvable",
        )
    parent = set(normalize_allowed_tool_names(parent_tool_names))
    scopes: list[dict[str, Any]] = []
    for declared in definition.connectors:
        connector_id = str(declared.get("connector") or "").strip()
        wanted_capabilities = {str(cap).strip().lower() for cap in declared.get("capabilities") or [] if str(cap).strip()}
        within_tool_actions = {str(action).strip().lower() for action in declared.get("actions") or [] if str(action).strip()}
        resolved = await resolve_connector_actions(connector_id)
        if not isinstance(resolved, Mapping) or not resolved.get("found"):
            raise SubagentWorkerError(
                f"Connector '{connector_id}' is not available to this owner",
                error_code="subagent_connector_scope_not_found",
                details={"connector": connector_id},
            )
        # Readiness is enforced at spawn: a scope on a connector the Owner has
        # not made ready would only ever fail at the target and the worker
        # would run without the capability it was declared with.
        readiness_state = str(resolved.get("readiness_state") or "").strip().lower()
        if readiness_state not in CONNECTOR_READY_STATES:
            raise SubagentWorkerError(
                f"Connector '{connector_id}' is not ready ({readiness_state or 'unknown'})",
                error_code="subagent_connector_scope_not_ready",
                details={"connector": connector_id, "readiness_state": readiness_state or None},
            )
        # The instance comes from the authenticated active profile binding the
        # catalog resolver read for this owner; it is recorded, never bound.
        instance_id = str(resolved.get("connector_instance_id") or "").strip() or None
        # Catalog capability id -> executable tool (toolsmith owner mapping).
        declared_capabilities = {
            str(item.get("id") or "").strip().lower(): str(item.get("tool_name") or "").strip().lower()
            for item in resolved.get("actions") or []
            if isinstance(item, Mapping)
        }
        unknown = sorted(cap for cap in wanted_capabilities if cap not in declared_capabilities)
        if unknown:
            raise SubagentWorkerError(
                f"Connector '{connector_id}' does not declare capability(ies): {', '.join(unknown)}",
                error_code="subagent_connector_scope_action_undeclared",
                details={"connector": connector_id, "capabilities": unknown},
            )
        tools = sorted({declared_capabilities[cap] for cap in wanted_capabilities if declared_capabilities[cap]})
        unavailable = sorted(tool for tool in tools if tool not in parent)
        if unavailable:
            raise SubagentWorkerError(
                f"Tool(s) {', '.join(unavailable)} are not executable by the calling turn; a worker cannot be granted them",
                error_code="subagent_connector_scope_tool_not_available",
                details={"connector": connector_id, "tools": unavailable},
            )
        if not tools:
            raise SubagentWorkerError(
                f"Connector '{connector_id}' capabilities resolve to no executable tool",
                error_code="subagent_connector_scope_tool_mismatch",
                details={"connector": connector_id},
            )
        scopes.append(
            {
                "connector": connector_id,
                "connector_instance_id": instance_id,
                "capabilities": sorted(wanted_capabilities),
                "tools": tools,
                "actions": sorted(within_tool_actions),
                "readiness_state": readiness_state,
            }
        )
    return scopes


CONNECTOR_READY_STATES: frozenset[str] = frozenset({"ready"})


# ---------------------------------------------------------------------------
# Nested authority: a caller's restrictions are ceilings for its workers
# ---------------------------------------------------------------------------


def _connector_scope_admitted_by(child: Mapping[str, Any], ceilings: list[dict[str, Any]]) -> bool:
    """A child connector scope may only name targets one caller scope already admits."""
    connector = str(child.get("connector") or "").strip().lower()
    child_tools = {str(t).lower() for t in child.get("tools") or []}
    child_actions = {str(a).lower() for a in child.get("actions") or []}
    child_instance = str(child.get("connector_instance_id") or "").lower()
    for ceiling in ceilings:
        if str(ceiling.get("connector") or "").strip().lower() != connector:
            continue
        ceiling_instance = str(ceiling.get("connector_instance_id") or "").lower()
        if ceiling_instance and child_instance != ceiling_instance:
            continue
        if not child_tools <= {str(t).lower() for t in ceiling.get("tools") or []}:
            continue
        ceiling_actions = {str(a).lower() for a in ceiling.get("actions") or []}
        if ceiling_actions and (not child_actions or not child_actions <= ceiling_actions):
            continue
        return True
    return False


# Ranked effort vocabulary (mirrors SUPPORTED_AGENT_TYPE_EFFORTS): a nested
# worker may never ask for more reasoning budget than its caller holds.
_EFFORT_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4}


def compose_effort_ceiling(caller_effort: Any, child_effort: Any) -> Any:
    """The lower of the two efforts; incomparable values keep the caller's ceiling."""
    if child_effort is None:
        return caller_effort
    if caller_effort is None:
        return child_effort
    if isinstance(caller_effort, int) and isinstance(child_effort, int) and not isinstance(caller_effort, bool):
        return min(caller_effort, child_effort)
    caller_rank = _EFFORT_RANK.get(str(caller_effort).strip().lower())
    child_rank = _EFFORT_RANK.get(str(child_effort).strip().lower())
    if caller_rank is None or child_rank is None:
        # Not comparable (numeric vs named, or unknown): the ceiling wins.
        return caller_effort
    return caller_effort if caller_rank <= child_rank else child_effort


def compose_model_ceiling(caller_model: str | None, child_model: str | None, *, agent_type: str) -> str | None:
    """A worker may not pick a different model than the worker that spawned it.

    Model identifiers are not ranked in KAIT, so "narrowing" cannot be derived
    from a name: when the caller pinned a model, the child either omits the
    field (inherits it) or names the same one. Anything else is refused, never
    silently resolved to the root processor's model.
    """
    if caller_model is None:
        return child_model
    if child_model is None or str(child_model).strip() == str(caller_model).strip():
        return caller_model
    raise SubagentWorkerError(
        f"Agent type '{agent_type}' requests model '{child_model}' but the calling worker is pinned to "
        f"'{caller_model}'; a nested worker cannot select another model",
        error_code="subagent_model_not_admitted",
        hint="Omit `model` to inherit the calling worker's model.",
        details={"agent_type": agent_type, "requested": child_model, "caller_model": caller_model},
    )


def compose_max_turns_ceiling(caller_max_turns: int | None, child_max_turns: int | None) -> int | None:
    if child_max_turns is None:
        return caller_max_turns
    if caller_max_turns is None:
        return child_max_turns
    return min(int(caller_max_turns), int(child_max_turns))


def compose_native_tools_ceiling(
    caller_native: list[str] | None, child_native: list[str] | None
) -> list[str] | None:
    """Provider-native routes: None = inherit, a list = intersection with the caller's.

    A caller that disabled every provider-native route (``tools: []`` ->
    ``[]``) must not see them restored because the child omitted ``tools``.
    """
    if caller_native is None:
        return child_native
    if child_native is None:
        return list(caller_native)
    allowed = {str(name).strip().lower() for name in caller_native}
    return sorted({str(name).strip().lower() for name in child_native} & allowed)


def compose_inherited_restrictions(
    caller: SubagentWorkerContract | None,
    *,
    agent_type: str,
    narrowing: ToolExposureNarrowing,
    permission_mode: str | None,
    hooks: Mapping[str, list[dict[str, Any]]],
    memory: dict[str, Any] | None,
    connector_scopes: list[dict[str, Any]] | None,
    worktree: dict[str, Any] | None,
    model: str | None = None,
    effort: Any = None,
    max_turns: int | None = None,
    native_tools: list[str] | None = None,
) -> dict[str, Any]:
    """Compose a new/resumed worker's surfaces with its caller's ceilings.

    Omitted surfaces inherit the caller's; declared surfaces may only narrow:
    permission modes compose (both hold), hooks accumulate (an ancestor veto is
    never dropped), memory nests under the caller's namespace, connector scopes
    must be admitted by the caller's, a worktree defaults to the caller's own
    checkout, and the RUN POLICY (model, effort, max_turns, provider-native
    routes) is capped by the caller's. Widening is refused explicitly.

    This matters because the worker turn runs on an invocation-local copy of
    the PERSISTED root processor config: a field left ``None`` on the contract
    means "the root's value", so an omitted field on a nested definition would
    otherwise restore the root's model, effort, iteration cap and full
    provider-native catalog behind the calling worker's back.
    """
    from kait_os_main.core.agents.worker_contract import compose_permission_modes

    if caller is None:
        return {
            "permission_mode": permission_mode,
            "hooks": dict(hooks),
            "memory": memory,
            "connector_scopes": connector_scopes,
            "worktree": worktree,
            "model": model,
            "effort": effort,
            "max_turns": max_turns,
            "native_tools": native_tools,
        }
    composed_mode = compose_permission_modes(caller.permission_mode, permission_mode)

    merged_hooks: dict[str, list[dict[str, Any]]] = {}
    for event, entries in (caller.hooks or {}).items():
        merged_hooks.setdefault(event, []).extend(dict(entry) for entry in entries)
    for event, entries in (hooks or {}).items():
        merged_hooks.setdefault(event, []).extend(dict(entry) for entry in entries)
    for event, entries in (caller.hooks or {}).items():
        for entry in entries:
            tool = str(entry.get("tool") or "")
            if not narrowing.admits(tool):
                raise SubagentWorkerError(
                    f"hooks.{event}: inherited hook tool '{tool}' is outside this worker's tools; "
                    "an ancestor hook cannot be dropped by omitting the tool",
                    error_code="subagent_hook_inherited_tool_unavailable",
                    details={"event": event, "tool": tool, "inherited_from": caller.worker_id},
                )

    if caller.memory:
        if memory is None:
            composed_memory: dict[str, Any] | None = dict(caller.memory)
        else:
            child_namespace = str(memory.get("namespace") or "")
            caller_namespace = str(caller.memory.get("namespace") or "")
            if child_namespace == caller_namespace or child_namespace.startswith(caller_namespace + "/"):
                composed_memory = dict(memory)
            else:
                # Re-root the child's namespace under the caller's: never a sibling.
                relative = child_namespace[len("/memory"):] if child_namespace.startswith("/memory/") else child_namespace
                composed_memory = {**memory, "namespace": f"{caller_namespace}{relative}"}
    else:
        composed_memory = memory

    if caller.connector_scopes is not None:
        if connector_scopes is None:
            composed_scopes: list[dict[str, Any]] | None = [dict(scope) for scope in caller.connector_scopes]
        else:
            widened = [scope for scope in connector_scopes if not _connector_scope_admitted_by(scope, caller.connector_scopes)]
            if widened:
                raise SubagentWorkerError(
                    "connector scope(s) not admitted by the calling worker's own scopes: "
                    + ", ".join(str(scope.get("connector")) for scope in widened),
                    error_code="subagent_connector_scope_widening",
                    details={"connectors": [scope.get("connector") for scope in widened]},
                )
            composed_scopes = connector_scopes
    else:
        composed_scopes = connector_scopes

    if caller.worktree and worktree is None:
        composed_worktree: dict[str, Any] | None = {
            **caller.worktree,
            "owner_worker_id": caller.worktree.get("owner_worker_id") or caller.worker_id,
        }
    else:
        composed_worktree = worktree

    return {
        "permission_mode": composed_mode,
        "hooks": merged_hooks,
        "memory": composed_memory,
        "connector_scopes": composed_scopes,
        "worktree": composed_worktree,
        "model": compose_model_ceiling(caller.model, model, agent_type=agent_type),
        "effort": compose_effort_ceiling(caller.effort, effort),
        "max_turns": compose_max_turns_ceiling(caller.max_turns, max_turns),
        "native_tools": compose_native_tools_ceiling(caller.native_tools, native_tools),
    }


def narrow_frozen_contract_by_caller(
    frozen: SubagentWorkerContract, caller: SubagentWorkerContract | None
) -> SubagentWorkerContract:
    """A resumed turn also honours the caller's CURRENT ceilings, permanently."""
    if caller is None:
        return frozen
    from kait_os_main.core.agents.worker_contract import compose_permission_modes

    update: dict[str, Any] = {
        "permission_mode": compose_permission_modes(caller.permission_mode, frozen.permission_mode),
        "effort": compose_effort_ceiling(caller.effort, frozen.effort),
        "max_turns": compose_max_turns_ceiling(caller.max_turns, frozen.max_turns),
        "native_tools": compose_native_tools_ceiling(caller.native_tools, frozen.native_tools),
    }
    if caller.model is not None and frozen.model != caller.model:
        # A worker resumed by a model-pinned caller runs under that pin; the
        # frozen contract never keeps a wider model than its current caller.
        update["model"] = caller.model
    hooks: dict[str, list[dict[str, Any]]] = {}
    for source in (caller.hooks or {}, frozen.hooks or {}):
        for event, entries in source.items():
            bucket = hooks.setdefault(event, [])
            for entry in entries:
                if dict(entry) not in bucket:
                    bucket.append(dict(entry))
    update["hooks"] = hooks
    if caller.memory:
        caller_namespace = str(caller.memory.get("namespace") or "")
        if frozen.memory is None:
            update["memory"] = dict(caller.memory)
        else:
            namespace = str(frozen.memory.get("namespace") or "")
            if namespace != caller_namespace and not namespace.startswith(caller_namespace + "/"):
                raise SubagentWorkerError(
                    "worker memory namespace is outside the calling worker's namespace",
                    error_code="subagent_memory_scope_conflict",
                    details={"worker_namespace": namespace, "caller_namespace": caller_namespace},
                )
    if caller.connector_scopes is not None:
        if frozen.connector_scopes is None:
            update["connector_scopes"] = [dict(scope) for scope in caller.connector_scopes]
        else:
            update["connector_scopes"] = [
                scope for scope in frozen.connector_scopes if _connector_scope_admitted_by(scope, caller.connector_scopes)
            ]
    if caller.worktree:
        caller_path = str(caller.worktree.get("path") or "").replace("\\", "/").rstrip("/").lower()
        if frozen.worktree is None:
            update["worktree"] = {**caller.worktree, "owner_worker_id": caller.worktree.get("owner_worker_id") or caller.worker_id}
        else:
            frozen_path = str(frozen.worktree.get("path") or "").replace("\\", "/").rstrip("/").lower()
            if frozen_path != caller_path and not frozen_path.startswith(caller_path + "/"):
                raise SubagentWorkerError(
                    "worker worktree is outside the calling worker's isolated checkout",
                    error_code="subagent_worktree_scope_conflict",
                    details={"worker_path": frozen.worktree.get("path"), "caller_path": caller.worktree.get("path")},
                )
    return frozen.model_copy(update=update)


def validate_worker_hooks(definition: AgentTypeDefinition, narrowing: ToolExposureNarrowing) -> dict[str, list[dict[str, Any]]]:
    """Every hook tool must already be executable by the worker; hooks grant nothing."""
    hooks = {event: [dict(entry) for entry in entries] for event, entries in (definition.hooks or {}).items()}
    for event, entries in hooks.items():
        for entry in entries:
            tool = str(entry.get("tool") or "").strip()
            if tool.lower() == SUBAGENT_TOOL_NAME:
                raise SubagentWorkerError(
                    f"hooks.{event}: the subagent tool may not be a hook (no spawn from hooks)",
                    error_code="subagent_hook_tool_forbidden",
                    details={"event": event, "tool": tool},
                )
            if not narrowing.admits(tool):
                raise SubagentWorkerError(
                    f"hooks.{event}: tool '{tool}' is outside the worker's tool narrowing; a hook cannot grant it",
                    error_code="subagent_hook_tool_not_available",
                    hint="Declare the hook tool in the definition's tools (and make sure the calling turn can execute it).",
                    details={"event": event, "tool": tool},
                )
    return hooks


def resolve_worker_native_tools(definition: AgentTypeDefinition) -> list[str] | None:
    """Provider-native routes a worker may keep (None = inherit parent config).

    Claude Code parity: `tools` omitted inherits everything; a declared list is
    the whole allow-list, so provider-native routes (web search, bash, memory,
    code execution, ...) survive only when named there, minus disallowedTools.
    """
    from kait_os_main.core.agents.worker_adapter import PROVIDER_NATIVE_TOOL_CONFIG_KEYS

    if definition.inherits_parent_tools and not definition.disallowed_tools:
        return None
    catalog = set(PROVIDER_NATIVE_TOOL_CONFIG_KEYS)
    declared = (
        catalog
        if definition.inherits_parent_tools
        else {name.strip().lower() for name in definition.declared_tools if name.strip().lower() in catalog}
    )
    disallowed = {name.strip().lower() for name in definition.disallowed_tools}
    return sorted(declared - disallowed)


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


async def count_active_worker_executions(db: Any, *, user_id: UUID, root_session_id: UUID | None = None) -> int:
    """Active worker turns for one user, optionally scoped to one root conversation.

    Must be called *after* ``lock_worker_admission_scope`` inside the same
    transaction: the count and the row that consumes the slot are only atomic
    under that mutex.
    """
    predicates = [
        ExecutionState.user_id == user_id,
        ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
        runnable_execution_filter_expression(),
        ExecutionState.input_data["source"].as_string() == SUBAGENT_WORKER_EXECUTION_SOURCE,
    ]
    if root_session_id is not None:
        predicates.append(
            ExecutionState.input_data[SUBAGENT_ROOT_SESSION_INPUT_KEY].as_string() == str(root_session_id)
        )
    result = await db.execute(select(func.count(ExecutionState.execution_id)).where(and_(*predicates)))
    return int(result.scalar_one() or 0)


async def admit_worker_execution(
    db: Any,
    *,
    caller: WorkerCallerContext,
    root_session_id: UUID,
    max_concurrent_workers: int,
) -> int:
    """Single admission owner for every NEW worker execution (spawn, resume, message-resume).

    Root lock first, then the lineage count, in the caller's transaction; the
    row that consumes the slot must be created before commit. Steering a
    running turn creates no execution and therefore never passes here.
    """
    await lock_session_continuation_scope(
        db,
        user_id=caller.user_id,
        session_id=root_session_id,
        ai_instance_id=caller.ai_instance_id,
    )
    active = await count_active_worker_executions(db, user_id=caller.user_id, root_session_id=root_session_id)
    if active >= max_concurrent_workers:
        raise SubagentWorkerError(
            f"{active} subagent workers are already active in this conversation; limit is {max_concurrent_workers}",
            error_code="subagent_concurrency_exceeded",
            hint="Wait for a worker to finish, read its result, or cancel one.",
        )
    return active


async def lock_worker_admission_scope(db: Any, *, caller: WorkerCallerContext) -> None:
    """Serialize spawn admission for one root conversation.

    Reuses the cross-dialect session/AI continuation mutex on the *root*
    session so concurrent spawns from the same tree cannot both pass the
    concurrency count (count-then-create is a TOCTOU without it). Lock order
    is always root scope -> worker (child) scope.
    """
    await lock_session_continuation_scope(
        db,
        user_id=caller.user_id,
        session_id=caller.effective_root_session_id,
        ai_instance_id=caller.ai_instance_id,
    )


async def list_worker_executions(db: Any, *, worker_id: UUID, user_id: UUID) -> list[ExecutionState]:
    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.session_id == worker_id,
                ExecutionState.user_id == user_id,
                ExecutionState.input_data["source"].as_string() == SUBAGENT_WORKER_EXECUTION_SOURCE,
            )
        )
        .order_by(ExecutionState.created_at.asc())
    )
    return list(result.scalars().all())


async def load_worker(db: Any, *, worker_id: UUID, caller: WorkerCallerContext) -> WorkerView:
    """Load a worker and prove the caller may address it."""
    result = await db.execute(select(ChatSession).where(ChatSession.session_id == worker_id))
    session = result.scalar_one_or_none()
    if session is None:
        raise SubagentWorkerError(f"Unknown subagent worker: {worker_id}", error_code="subagent_worker_not_found")
    if UUID(str(session.user_id)) != caller.user_id or UUID(str(session.ai_instance_id)) != caller.ai_instance_id:
        # Same error as not-found: a foreign caller must not learn the handle exists.
        raise SubagentWorkerError(f"Unknown subagent worker: {worker_id}", error_code="subagent_worker_not_found")

    executions = await list_worker_executions(db, worker_id=worker_id, user_id=caller.user_id)
    view = WorkerView(session=session, executions=executions)
    try:
        contract = view.contract
    except SubagentWorkerContractError as exc:
        raise SubagentWorkerError(str(exc), error_code="subagent_worker_contract_invalid") from exc
    if contract is None:
        raise SubagentWorkerError(f"Unknown subagent worker: {worker_id}", error_code="subagent_worker_not_found")
    if UUID(contract.parent_session_id) != caller.session_id:
        raise SubagentWorkerError(
            "This worker belongs to a different conversation",
            error_code="subagent_worker_foreign_session",
        )
    return view


# ---------------------------------------------------------------------------
# Status / result projection
# ---------------------------------------------------------------------------


def _status_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


_STATUS_COMPLETED = _status_value(ExecutionStatus.COMPLETED)
_STATUS_FAILED = _status_value(ExecutionStatus.FAILED)
_STATUS_TIMEOUT = _status_value(ExecutionStatus.TIMEOUT)
_STATUS_INTERRUPTED = _status_value(ExecutionStatus.INTERRUPTED)
_STATUS_RUNNING = _status_value(ExecutionStatus.RUNNING)


def _execution_status_text(state: Any) -> str:
    return _status_value(getattr(state, "status", ""))


def describe_execution_outcome(state: Any) -> dict[str, Any]:
    """Map ExecutionState onto the worker status vocabulary. Interrupted != completed."""
    status = _execution_status_text(state)
    error_info = getattr(state, "error_info", None)
    error_info = error_info if isinstance(error_info, dict) else None
    reason: str | None = None
    worker_status: str
    if status == _STATUS_COMPLETED:
        worker_status = WORKER_STATUS_COMPLETED
    elif status == _STATUS_FAILED:
        worker_status = WORKER_STATUS_FAILED
        reason = derive_pipeline_interrupted_reason(status=status, error_info=error_info)
    elif status == _STATUS_TIMEOUT:
        worker_status = WORKER_STATUS_TIMEOUT
        reason = derive_pipeline_interrupted_reason(status=status, error_info=error_info)
    elif status == _STATUS_INTERRUPTED:
        reason = derive_pipeline_interrupted_reason(status=status, error_info=error_info)
        category = str((error_info or {}).get("reason_category") or "").strip().lower()
        if is_explicit_user_stop(error_info) or category == "cancel" or reason in {"cancelled", "user_cancelled"}:
            worker_status = WORKER_STATUS_CANCELLED
        else:
            worker_status = WORKER_STATUS_PARTIAL
    elif status == _STATUS_RUNNING:
        worker_status = WORKER_STATUS_RUNNING
    else:
        worker_status = WORKER_STATUS_PENDING
    return {
        "status": worker_status,
        "execution_status": status or None,
        "reason": reason,
        "terminal": worker_status in WORKER_TERMINAL_STATUSES,
    }


def _final_output_text(state: Any) -> str | None:
    """Materialized final output as text. UCF parts are extracted, not JSON-dumped."""
    value = getattr(state, "final_output", None)
    if value in (None, "", [], {}):
        return None
    if isinstance(value, str):
        return value
    try:
        from kait_os_main.core.common.content import extract_text

        text = extract_text(value)
        if str(text or "").strip():
            return str(text)
    except Exception:
        pass
    try:
        from kait_os_main.utils.json_utils import safe_json_dumps

        return safe_json_dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)


def describe_worker(view: WorkerView) -> dict[str, Any]:
    contract = view.contract
    latest = view.latest_execution
    outcome = describe_execution_outcome(latest) if latest is not None else {
        "status": WORKER_STATUS_PENDING,
        "execution_status": None,
        "reason": None,
        "terminal": False,
    }
    latest_contract = view.latest_contract if latest is not None else contract
    return {
        "worker_id": str(view.worker_id),
        "subagent_type": contract.agent_type if contract else None,
        "depth": contract.depth if contract else None,
        "turns": view.turns,
        **describe_worker_surfaces(latest_contract or contract),
        "execution_id": str(latest.execution_id) if latest is not None else None,
        "created_at": view.session.created_at.isoformat() if getattr(view.session, "created_at", None) else None,
        "updated_at": (
            latest.updated_at.isoformat() if latest is not None and getattr(latest, "updated_at", None) else None
        ),
        **outcome,
    }


def describe_worker_surfaces(contract: SubagentWorkerContract | None) -> dict[str, Any]:
    """permissionMode / hooks / memory / worktree as the caller may see them."""
    if contract is None:
        return {"permission_mode": None, "hooks": {}, "memory": None, "worktree": None}
    worktree = contract.worktree
    return {
        "permission_mode": contract.permission_mode,
        "hooks": {event: len(entries) for event, entries in (contract.hooks or {}).items()},
        "memory": (
            {"scope": contract.memory.get("scope"), "namespace": contract.memory.get("namespace")}
            if contract.memory
            else None
        ),
        "worktree": (
            {
                "path": worktree.get("path"),
                "branch": worktree.get("branch"),
                "state": worktree.get("state"),
                "last_receipt": worktree.get("last_receipt"),
            }
            if worktree
            else None
        ),
    }


def describe_worker_result(view: WorkerView) -> dict[str, Any]:
    latest = view.latest_execution
    summary = describe_worker(view)
    if latest is None or not summary["terminal"]:
        summary["content"] = None
        summary["result_ready"] = False
        return summary
    summary["content"] = _final_output_text(latest)
    summary["result_ready"] = True
    return summary


# ---------------------------------------------------------------------------
# Producers
# ---------------------------------------------------------------------------


def _worker_session_name(definition_name: str, prompt: str) -> str:
    head = " ".join(str(prompt or "").split())[:60]
    return f"[{WORKER_SESSION_NAME_PREFIX}:{definition_name}] {head}".strip()


def build_worker_turn_input(
    *,
    contract: SubagentWorkerContract,
    worker_id: UUID,
    ai_instance_id: UUID,
    user_id: UUID,
    prompt: str,
    attachments: list[Any] | None = None,
    fork_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metadata = with_actor_metadata(
        {
            "source": SUBAGENT_WORKER_EXECUTION_SOURCE,
            "subagent_worker": {
                "worker_id": str(worker_id),
                "turn_kind": contract.turn_kind,
                "agent_type": contract.agent_type,
                "depth": contract.depth,
                "parent_session_id": contract.parent_session_id,
                "parent_execution_id": contract.parent_execution_id,
                "parent_tool_call_id": contract.parent_tool_call_id,
            },
        },
        sender_type="ai",
        sender_id=ai_instance_id,
        ai_instance_id=ai_instance_id,
    )
    input_data: dict[str, Any] = {
        "source": SUBAGENT_WORKER_EXECUTION_SOURCE,
        "ai_instance_id": str(ai_instance_id),
        "session_id": str(worker_id),
        "user_message": prompt,
        "attachments": list(attachments or []),
        "input_type": "text",
        "world_session_id": None,
        "metadata": metadata,
        "interrupt_mode": "save",
    }
    input_data = ensure_execution_identity_metadata(
        input_data,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        origin=SUBAGENT_WORKER_EXECUTION_SOURCE,
    )
    embedded = embed_worker_contract(input_data, contract)
    if fork_snapshot is not None:
        embedded[SUBAGENT_FORK_SNAPSHOT_INPUT_KEY] = fork_snapshot
    from kait_os_main.core.execution.external_input_boundary import bind_child_boundary
    from kait_os_main.tools.tool_context import get_tool_execution_context

    bind_child_boundary(embedded, get_tool_execution_context())
    return embedded


async def _admit_and_enqueue_worker_turn(
    db: Any,
    *,
    caller: WorkerCallerContext,
    worker_id: UUID,
    contract: SubagentWorkerContract,
    prompt: str,
    session_name: str | None,
    attachments: list[Any] | None,
    worker_scope_locked: bool = False,
    fork_snapshot: dict[str, Any] | None = None,
) -> WorkerTurnReceipt:
    execution_id = uuid4()
    if not worker_scope_locked:
        await lock_session_continuation_scope(
            db,
            user_id=caller.user_id,
            session_id=worker_id,
            ai_instance_id=caller.ai_instance_id,
            allow_missing_session=True,
        )
    await crud_chat_session.upsert_session(
        db=db,
        session_id=worker_id,
        user_id=caller.user_id,
        ai_instance_id=caller.ai_instance_id,
        name=session_name,
    )
    try:
        await assert_session_runnable_rollout_available(
            db,
            user_id=caller.user_id,
            session_id=worker_id,
            ai_instance_id=caller.ai_instance_id,
        )
    except SessionRunnableAdmissionBlockedError as exc:
        raise SubagentWorkerError(
            "Session runnable slot rollout is unavailable for the worker session",
            error_code="subagent_worker_admission_blocked",
            details=dict(getattr(exc, "detail", {}) or {}),
        ) from exc

    input_data = build_worker_turn_input(
        contract=contract,
        worker_id=worker_id,
        ai_instance_id=caller.ai_instance_id,
        user_id=caller.user_id,
        prompt=prompt,
        attachments=attachments,
        fork_snapshot=fork_snapshot,
    )
    await crud_execution_state.create_execution_state(
        db=db,
        execution_id=execution_id,
        session_id=worker_id,
        ai_instance_id=caller.ai_instance_id,
        user_id=caller.user_id,
        input_data=input_data,
        # Forked workers bear the canonical Parent-snapshot locator so the
        # existing lifecycle (validate -> scrub/tombstone on Parent history
        # delete) governs their copy; the validator accepts worker lineage.
        parent_snapshot_session_id=caller.session_id if fork_snapshot is not None else None,
    )
    await db.commit()
    try:
        await enqueue_graph_execution(str(execution_id))
    except Exception as exc:
        logger.error("[SubagentWorker] enqueue failed for %s: %s", execution_id, exc, exc_info=True)
        # A pending row that never reaches the queue must not occupy the
        # lineage quota forever: terminalize it as cancelled (recoverable by a
        # fresh spawn/resume) before reporting the failure.
        released = False
        try:
            released = await crud_execution_state.cancel_execution(
                db=db,
                execution_id=execution_id,
                user_id=caller.user_id,
                reason=SUBAGENT_CANCEL_REASON,
                reason_category="cancel",
                message=f"enqueue failed: {exc}",
            )
            await db.commit()
        except Exception as cancel_exc:  # noqa: BLE001 - report both, never mask the enqueue failure
            logger.error("[SubagentWorker] releasing unqueued turn %s failed: %s", execution_id, cancel_exc)
        raise SubagentWorkerError(
            f"Worker execution was persisted but could not be enqueued: {exc}",
            error_code="subagent_worker_enqueue_failed",
            hint="The unqueued turn was cancelled; spawn or resume again." if released else "The pending turn could not be released; cancel it by worker_id.",
            details={"execution_id": str(execution_id), "worker_id": str(worker_id), "released": released},
        ) from exc
    return WorkerTurnReceipt(worker_id=worker_id, execution_id=execution_id, contract=contract)


async def spawn_worker(
    db: Any,
    *,
    caller: WorkerCallerContext,
    definition: AgentTypeDefinition,
    system_prompt: str,
    prompt: str,
    parent_tool_names: list[str],
    background: bool,
    fork_context: bool,
    max_depth: int,
    max_concurrent_workers: int,
    attachments: list[Any] | None = None,
    request_metadata: Mapping[str, Any] | None = None,
    processor_config: Mapping[str, Any] | None = None,
    resolve_connector_actions: Any = None,
    isolation: str | None = None,
) -> WorkerTurnReceipt:
    """Create the child session + first execution and enqueue it.

    ``isolation`` is the call-site override (Claude Code ``Agent(isolation=)``);
    the definition's ``isolation`` applies when the call omits it.
    """
    if definition.unsupported_settings:
        raise SubagentWorkerError(
            "Agent type declares settings KAIT does not implement: "
            + ", ".join(definition.unsupported_settings),
            error_code="subagent_definition_unsupported_settings",
            hint="Remove the setting from the definition or wait for the owner surface that implements it.",
            details={"unsupported_settings": list(definition.unsupported_settings)},
        )
    # Skill preload (`skills:`): full bodies resolved through the owner Skill
    # snapshot/profile/body-loader, size-checked and digested now; grants no tool.
    skill_receipts: list[dict[str, Any]] = []
    if definition.skills:
        from kait_os_main.services.execution.subagent_worker_skills import (
            SkillPreloadError,
            resolve_worker_skill_preloads,
        )

        try:
            skill_receipts = await resolve_worker_skill_preloads(
                db,
                user_id=caller.user_id,
                parent_processor_id=caller.processor_id,
                request_metadata=request_metadata,
                processor_config=processor_config,
                names=definition.skills,
            )
        except SkillPreloadError as exc:
            raise SubagentWorkerError(str(exc), error_code=exc.error_code, details=exc.details) from exc
    # Connector action scopes (`connectors:`): exact connector + tool + action
    # targets, validated against the connector's declared actions and the
    # parent's current tools; enforced on the prepared target at execution.
    connector_scopes = await resolve_worker_connector_scopes(
        definition,
        parent_tool_names=parent_tool_names,
        resolve_connector_actions=resolve_connector_actions,
    )
    # Lineage limits only ever tighten: a worker caller's frozen limits cap the
    # processor profile's values for everything it spawns.
    if caller.max_depth is not None:
        max_depth = min(max_depth, caller.max_depth)
    if caller.max_concurrent_workers is not None:
        max_concurrent_workers = min(max_concurrent_workers, caller.max_concurrent_workers)
    depth = caller.depth + 1
    if depth > max_depth:
        raise SubagentWorkerError(
            f"Subagent nesting depth {depth} exceeds the processor limit {max_depth}",
            error_code="subagent_depth_exceeded",
        )
    root_session_id = caller.effective_root_session_id
    await admit_worker_execution(
        db,
        caller=caller,
        root_session_id=root_session_id,
        max_concurrent_workers=max_concurrent_workers,
    )

    worker_id = uuid4()
    narrowing = build_worker_tool_narrowing(
        parent_tool_names=parent_tool_names,
        definition=definition,
        allow_nested_spawn=depth < max_depth,
    )
    # hooks: declared registered tools inside the narrowing (never a grant).
    hooks = validate_worker_hooks(definition, narrowing)
    # memory: a Corpus namespace under the caller's authorized scope.
    from kait_os_main.core.agents.worker_memory import (
        WorkerMemoryScopeError,
        render_worker_memory_notice,
        resolve_worker_memory_namespace,
    )
    from kait_os_main.services.execution.subagent_worker_worktree import (
        WorktreeError,
        provision_worker_worktree,
        settle_worker_worktree,
        trusted_project_root,
    )

    memory: dict[str, Any] | None = None
    if definition.memory:
        try:
            memory = resolve_worker_memory_namespace(
                agent_type=definition.name,
                scope=definition.memory,
                project_root=trusted_project_root(request_metadata),
            )
        except WorkerMemoryScopeError as exc:
            raise SubagentWorkerError(str(exc), error_code=exc.error_code, details=exc.details) from exc
        system_prompt = f"{system_prompt.rstrip()}\n\n{render_worker_memory_notice(memory)}"
    # isolation: worktree, provisioned only after admission so a refused spawn
    # never leaves a checkout behind.
    effective_isolation = str(isolation or definition.isolation or "").strip().lower() or None
    if effective_isolation not in (None, "worktree"):
        raise SubagentWorkerError(
            f"Unsupported isolation: {effective_isolation!r} (expected 'worktree')",
            error_code="subagent_isolation_unsupported",
        )
    worktree: dict[str, Any] | None = None
    if effective_isolation == "worktree":
        try:
            worktree = await provision_worker_worktree(
                db, user_id=caller.user_id, worker_id=worker_id, request_metadata=request_metadata
            )
        except WorktreeError as exc:
            raise SubagentWorkerError(str(exc), error_code=exc.error_code, details=exc.details) from exc
    contract = SubagentWorkerContract(
        worker_id=str(worker_id),
        turn_kind=WORKER_TURN_KIND_SPAWN,
        agent_type=definition.name,
        source_kind=str(definition.source_kind),
        parent_session_id=str(caller.session_id),
        root_session_id=str(root_session_id),
        ancestor_session_ids=caller.child_ancestor_session_ids,
        parent_execution_id=str(caller.execution_id),
        parent_ai_instance_id=str(caller.ai_instance_id),
        parent_tool_call_id=caller.tool_call_id,
        parent_processor_id=caller.processor_id,
        parent_node_id=caller.node_id,
        depth=depth,
        max_depth=max_depth,
        max_concurrent_workers=max_concurrent_workers,
        system_prompt=system_prompt,
        tool_narrowing=narrowing.to_payload(),
        fork_context=bool(fork_context),
        background=bool(background),
        skills_preload=list(definition.skills),
        skills_preload_receipts=skill_receipts,
        **compose_inherited_restrictions(
            caller.contract,
            agent_type=definition.name,
            narrowing=narrowing,
            permission_mode=definition.permission_mode,
            hooks=hooks,
            memory=memory,
            connector_scopes=connector_scopes,
            worktree=worktree,
            model=definition.model,
            effort=definition.effort,
            max_turns=definition.max_turns,
            native_tools=resolve_worker_native_tools(definition),
        ),
    )
    try:
        fork_snapshot = await capture_fork_snapshot(db, caller=caller) if fork_context else None
        return await _admit_and_enqueue_worker_turn(
            db,
            caller=caller,
            worker_id=worker_id,
            contract=contract,
            prompt=prompt,
            session_name=_worker_session_name(definition.name, prompt),
            attachments=attachments,
            fork_snapshot=fork_snapshot,
        )
    except Exception:
        if worktree is not None:
            # The turn never ran: the fresh checkout is unchanged and is removed.
            try:
                await settle_worker_worktree(db, user_id=caller.user_id, worker_id=worker_id, worktree=worktree)
            except Exception as cleanup_exc:  # noqa: BLE001 - report the original failure
                logger.error("[SubagentWorker] worktree cleanup after failed spawn failed: %s", cleanup_exc)
        raise


async def capture_fork_snapshot(
    db: Any, *, caller: WorkerCallerContext, current_turn_context: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Canonical parent snapshot: durable rows under the lock + the caller's LIVE turn.

    Locks the parent scope, re-reads durable history after the lock, composes it
    with the model-visible messages the calling loop published for this exact
    occurrence, projects everything through the one disclosure allow-list and
    returns the envelope. Never a free text replay of the transcript.

    ``current_turn_context`` defaults to the ambient tool execution context (the
    runtime-owned channel the loop publishes into); tests inject it directly.
    """
    from kait_os_main.core.agents.worker_current_turn import current_turn_rows_from_context
    from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
        PARENT_SESSION_SNAPSHOT_PROFILE_WORKER,
        capture_parent_session_snapshot_for_delegation,
    )

    if current_turn_context is None:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        current_turn_context = get_tool_execution_context()
    current_turn_rows, live_boundary = current_turn_rows_from_context(
        current_turn_context, expected_execution_id=str(caller.execution_id)
    )

    return await capture_parent_session_snapshot_for_delegation(
        db,
        user_id=caller.user_id,
        parent_session_id=caller.session_id,
        parent_ai_instance_id=caller.ai_instance_id,
        # Same AI continuing the same work: the worker profile keeps the
        # Parent's tool exchanges; private/secret classes stay excluded and
        # every omission is receipted in the envelope body.
        profile=PARENT_SESSION_SNAPSHOT_PROFILE_WORKER,
        current_turn_rows=current_turn_rows,
        current_turn_status=str(live_boundary.get("current_turn_status") or ""),
        boundary={
            **live_boundary,
            "parent_execution_id": str(caller.execution_id),
            "parent_tool_call_id": caller.tool_call_id,
            "parent_session_id": str(caller.session_id),
        },
    )


async def resume_worker(
    db: Any,
    *,
    caller: WorkerCallerContext,
    worker_id: UUID,
    prompt: str,
    background: bool,
    attachments: list[Any] | None = None,
    parent_tool_names: list[str] | None = None,
) -> WorkerTurnReceipt:
    """Append a new turn to an existing worker session (never revives an execution).

    Lock order is root scope -> worker scope. The busy recheck runs inside the
    worker mutex, the lineage quota is counted under the root mutex, and the
    frozen tool narrowing is intersected with the caller's *current* executable
    tools so a parent-side revoke reaches the resumed turn.
    """
    # Authority first (cheap, no lock).
    authority_view = await load_worker(db, worker_id=worker_id, caller=caller)
    frozen_contract = authority_view.contract
    assert frozen_contract is not None
    root_session_id = UUID(frozen_contract.effective_root_session_id)
    await lock_session_continuation_scope(
        db,
        user_id=caller.user_id,
        session_id=root_session_id,
        ai_instance_id=caller.ai_instance_id,
    )
    await lock_session_continuation_scope(
        db,
        user_id=caller.user_id,
        session_id=worker_id,
        ai_instance_id=caller.ai_instance_id,
    )
    view = await load_worker(db, worker_id=worker_id, caller=caller)
    active = [state for state in view.executions if _execution_status_text(state) in {"pending", "running"}]
    if active:
        raise SubagentWorkerError(
            "Worker is still running its current turn",
            error_code="subagent_worker_busy",
            hint="Wait with action=result wait=true, or cancel the current turn first.",
            details={"execution_id": str(active[-1].execution_id)},
        )
    latest = view.latest_execution
    if latest is not None and is_owner_explicit_stop(getattr(latest, "error_info", None)):
        # A person stopped this worker. The AI may not quietly restart it; the
        # owner resumes it (or spawns a new one) on purpose. A stop the parent
        # AI itself requested (stop_actor resident_ai) does not block.
        raise SubagentWorkerError(
            "Worker was stopped by the owner; AI-initiated resume is blocked",
            error_code="subagent_worker_stopped_by_owner",
            details={"execution_id": str(latest.execution_id)},
        )
    # The latest turn's contract is the ceiling: once narrowed, never widened.
    base_contract = view.latest_contract or view.contract
    assert base_contract is not None
    # Lineage quota for the NEW execution (root lock already held above).
    active = await count_active_worker_executions(db, user_id=caller.user_id, root_session_id=root_session_id)
    if active >= base_contract.max_concurrent_workers:
        raise SubagentWorkerError(
            f"{active} subagent workers are already active in this conversation; "
            f"limit is {base_contract.max_concurrent_workers}",
            error_code="subagent_concurrency_exceeded",
            hint="Wait for a worker to finish, read its result, or cancel one.",
        )
    narrowing_payload: dict[str, Any] | None = None
    if parent_tool_names is not None:
        # Frozen allow-list intersected with the caller's current executable
        # tools: never widen, and a tool revoked on the parent since spawn stays
        # revoked here.
        current = ToolExposureNarrowing.build(allowed=parent_tool_names, owner="caller_current")
        narrowing_payload = ToolExposureNarrowing.build(
            allowed=[name for name in base_contract.narrowing.allowed if current.admits(name)],
            owner=TOOL_NARROWING_OWNER,
        ).to_payload()
    contract = base_contract.with_turn(
        turn_kind=WORKER_TURN_KIND_RESUME,
        parent_execution_id=caller.execution_id,
        parent_tool_call_id=caller.tool_call_id,
        parent_processor_id=caller.processor_id,
        background=background,
        tool_narrowing=narrowing_payload,
        parent_node_id=caller.node_id,
    )
    # A caller that is itself a worker applies its CURRENT ceilings to the
    # resumed turn (they only ever narrow; the frozen contract keeps them).
    contract = narrow_frozen_contract_by_caller(contract, caller.contract)
    if contract.worktree:
        # The resumed turn binds to the same checkout: verified as owned and
        # on the recorded branch, or re-provisioned from the recorded base
        # when a previous terminal removed it as unchanged. Anything else
        # refuses the turn rather than running in the wrong directory.
        from kait_os_main.services.execution.subagent_worker_worktree import WorktreeError, verify_worker_worktree

        try:
            record = await verify_worker_worktree(
                db, user_id=caller.user_id, worker_id=worker_id, worktree=contract.worktree
            )
        except WorktreeError as exc:
            raise SubagentWorkerError(str(exc), error_code=exc.error_code, details=exc.details) from exc
        contract = contract.with_worktree(record)
    spawn_input = getattr(view.spawn_execution, "input_data", None)
    fork_snapshot = (
        spawn_input.get(SUBAGENT_FORK_SNAPSHOT_INPUT_KEY) if isinstance(spawn_input, Mapping) else None
    )
    return await _admit_and_enqueue_worker_turn(
        db,
        caller=caller,
        worker_id=worker_id,
        contract=contract,
        prompt=prompt,
        session_name=None,
        attachments=attachments,
        # The worker scope mutex is already held by this transaction (taken
        # above before the busy recheck). Taking it again would require a
        # reentrant lock; the API records ownership instead.
        worker_scope_locked=True,
        # A forked worker keeps its original parent snapshot on every turn so the
        # fork boundary is stable and the child history stays canonical.
        fork_snapshot=fork_snapshot if isinstance(fork_snapshot, dict) else None,
    )


async def message_worker(
    db: Any,
    *,
    caller: WorkerCallerContext,
    worker_id: UUID,
    prompt: str,
    background: bool,
    attachments: list[Any] | None = None,
    parent_tool_names: list[str] | None = None,
) -> dict[str, Any]:
    """Send a follow-up to a worker whatever its state (Claude Code SendMessage parity).

    running   -> steer the live turn through the existing durable pending-input
                 wake (same owner as the Studio "inject" endpoint); no new turn.
    pending   -> refused as busy: the turn has not started, so there is no live
                 loop to steer and no second pending turn may be queued.
    terminal  -> a new turn on the same worker session (``resume_worker``).
    """
    view = await load_worker(db, worker_id=worker_id, caller=caller)
    latest = view.latest_execution
    latest_status = _execution_status_text(latest) if latest is not None else ""
    if latest_status == _STATUS_RUNNING:
        from kait_os_main.services.execution.runtime_wake_dispatch import dispatch_existing_execution_input_wake

        metadata = with_actor_metadata(
            {
                "source": SUBAGENT_WORKER_MESSAGE_SOURCE,
                "subagent_worker": {
                    "worker_id": str(view.worker_id),
                    "turn_kind": "message",
                    "parent_session_id": str(caller.session_id),
                    "parent_execution_id": str(caller.execution_id),
                    "parent_tool_call_id": caller.tool_call_id,
                },
            },
            sender_type="ai",
            sender_id=caller.ai_instance_id,
            ai_instance_id=caller.ai_instance_id,
        )
        dispatch = await dispatch_existing_execution_input_wake(
            execution_id=UUID(str(latest.execution_id)),
            user_message=prompt,
            attachments=list(attachments or []),
            metadata=metadata,
            source=SUBAGENT_WORKER_MESSAGE_SOURCE,
        )
        if not dispatch.accepted:
            raise SubagentWorkerError(
                f"Worker is running but the message could not be delivered ({dispatch.reason})",
                error_code="subagent_worker_message_not_delivered",
                details={"execution_id": str(latest.execution_id), "reason": dispatch.reason},
            )
        return {
            "delivery": "steered",
            "worker_id": str(view.worker_id),
            "execution_id": str(latest.execution_id),
            "pending_count": dispatch.pending_count,
            "status": WORKER_STATUS_RUNNING,
        }
    if latest_status == _status_value(ExecutionStatus.PENDING):
        raise SubagentWorkerError(
            "Worker turn is queued but has not started; it cannot be steered yet",
            error_code="subagent_worker_busy",
            hint="Wait with action=result wait=true, or cancel the pending turn first.",
            details={"execution_id": str(latest.execution_id)},
        )
    receipt = await resume_worker(
        db,
        caller=caller,
        worker_id=worker_id,
        prompt=prompt,
        background=background,
        attachments=attachments,
        parent_tool_names=parent_tool_names,
    )
    return {
        "delivery": "resumed",
        "worker_id": str(receipt.worker_id),
        "execution_id": str(receipt.execution_id),
        "receipt": receipt,
    }


# ---------------------------------------------------------------------------
# Waiting, cancelling, background ack
# ---------------------------------------------------------------------------


async def _load_execution_state_fresh(execution_id: UUID) -> ExecutionState | None:
    async with db_runtime.AsyncSessionLocal() as db:
        return await crud_execution_state.get_execution_state(db, execution_id)


async def wait_for_worker_terminal(
    execution_id: UUID,
    *,
    timeout_seconds: float,
    poll_interval: float = WORKER_POLL_INTERVAL_SECONDS,
) -> ExecutionState | None:
    """Poll durable state until terminal or timeout. Returns the last observed state."""
    deadline = asyncio.get_running_loop().time() + max(0.0, float(timeout_seconds))
    state: ExecutionState | None = None
    while True:
        state = await _load_execution_state_fresh(execution_id)
        if state is not None and is_terminal_execution_status(_execution_status_text(state)):
            return state
        if asyncio.get_running_loop().time() >= deadline:
            return state
        await asyncio.sleep(poll_interval)


async def mark_worker_turn_background(execution_id: UUID) -> bool:
    """A foreground wait that gave up becomes background: terminal fact delivery must follow."""
    async with db_runtime.AsyncSessionLocal() as db:
        state = await crud_execution_state.get_execution_state(db, execution_id)
        if state is None:
            return False
        contract = extract_worker_contract_from_input_data(state.input_data)
        if contract is None:
            return False
        if contract.background:
            return True
        if is_terminal_execution_status(_execution_status_text(state)):
            return False
        from sqlalchemy.orm.attributes import flag_modified

        from kait_os_main.core.agents.worker_contract import SUBAGENT_WORKER_PIPELINE_KEY
        from kait_os_main.core.orchestration.graph.execution.context_keys import (
            REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
        )

        locator = getattr(state, "parent_snapshot_session_id", None)
        if locator is not None:
            # A forked worker's whole-JSON rewrite must not race the Parent
            # snapshot lifecycle (scrub/tombstone): take its mutex, then reload.
            from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
                lock_parent_session_snapshot_scope,
            )

            await lock_parent_session_snapshot_scope(
                db,
                user_id=UUID(str(state.user_id)),
                parent_session_id=UUID(str(locator)),
                parent_ai_instance_id=UUID(str(state.ai_instance_id)),
            )
            from kait_os_main.services.execution.subagent_worker_continuation import (
                load_execution_state_fresh_under_lock,
            )

            # Identity-map bypass: the whole-JSON rewrite below must start from
            # the row as it is AFTER the lock (a concurrent scrub is kept).
            state = await load_execution_state_fresh_under_lock(db, execution_id)
            if state is None or is_terminal_execution_status(_execution_status_text(state)):
                return False
            contract = extract_worker_contract_from_input_data(state.input_data)
            if contract is None:
                return False
            if contract.background:
                return True

        updated_input = dict(state.input_data or {})
        server_owned = dict(updated_input.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {})
        server_owned[SUBAGENT_WORKER_PIPELINE_KEY] = contract.model_copy(update={"background": True}).to_payload()
        updated_input[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned
        state.input_data = updated_input
        flag_modified(state, "input_data")
        await db.commit()
        return True


async def cancel_worker(db: Any, *, caller: WorkerCallerContext, worker_id: UUID) -> dict[str, Any]:
    view = await load_worker(db, worker_id=worker_id, caller=caller)
    latest = view.latest_execution
    if latest is None:
        raise SubagentWorkerError("Worker has no execution to cancel", error_code="subagent_worker_not_running")
    # Actor-aware stop: the parent AI cancels with the *system* cancel reason
    # ("cancelled" -> category cancel), never the owner's "user_cancelled", and
    # is recorded as the stop actor. Every accepted stop ends the turn without
    # auto-continuation; only a person's stop (Studio/API) blocks AI-initiated
    # resume (see resume_worker, liveness_policy.is_owner_explicit_stop).
    outcome = await request_execution_cancel(
        db,
        execution_id=UUID(str(latest.execution_id)),
        user_id=caller.user_id,
        reason=SUBAGENT_CANCEL_REASON,
        message="Cancelled by the parent AI via subagent.cancel",
        source="subagent_worker_cancel",
        actor={
            "kind": "resident_ai",
            "id": str(caller.ai_instance_id),
            "surface": "subagent_worker_cancel",
        },
    )
    if outcome.kind in {CANCEL_OUTCOME_NOT_FOUND, CANCEL_OUTCOME_NOT_CANCELLABLE}:
        raise SubagentWorkerError(
            f"Worker is not running (status: {outcome.status_before or 'unknown'})",
            error_code="subagent_worker_not_running",
        )
    if not outcome.accepted:
        raise SubagentWorkerError(
            f"Cancellation could not be delivered ({outcome.kind})",
            error_code="subagent_worker_cancel_failed",
            details={"detail": outcome.detail},
        )
    return {
        "worker_id": str(view.worker_id),
        "execution_id": str(latest.execution_id),
        "cancel": outcome.kind,
        "status": WORKER_STATUS_CANCELLED if outcome.kind == "pending_cancelled" else WORKER_STATUS_RUNNING,
        "note": (
            "Cancellation requested; the worker persists its partial output and then terminalizes."
            if outcome.kind == "running_cancel_requested"
            else "Pending worker turn cancelled before it started."
        ),
    }


def build_worker_background_ack(receipt: WorkerTurnReceipt, *, action: str) -> dict[str, Any]:
    # Task occurrence identity is the child *execution* (one per turn); the
    # public handle stays the stable worker_id. This keeps the terminal fact
    # idempotency key unique per turn even within one parent execution.
    ack = build_tool_background_task_ack(
        tool_task_id=str(receipt.execution_id),
        tool_name=SUBAGENT_TOOL_NAME,
        handle_field="worker_id",
        handle_id=str(receipt.worker_id),
        message=(
            "Subagent worker is running in the background. Its terminal result arrives as a "
            "tool_background_task journal fact; use action=status/result only for manual inspection."
        ),
    )
    ack.update(
        {
            "action": action,
            "worker_id": str(receipt.worker_id),
            "execution_id": str(receipt.execution_id),
            "subagent_type": receipt.contract.agent_type,
            "depth": receipt.contract.depth,
        }
    )
    return ack


def build_worker_terminal_snapshot(
    state: Any,
    contract: SubagentWorkerContract,
    *,
    worktree: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compact terminal SSOT for the parent's journal fact."""
    outcome = describe_execution_outcome(state)
    content = _final_output_text(state)
    execution_id_text = str(getattr(state, "execution_id", "") or "")
    surfaces = describe_worker_surfaces(contract)
    if worktree is not None:
        surfaces["worktree"] = dict(worktree)
    return {
        **surfaces,
        "tool_name": SUBAGENT_TOOL_NAME,
        # One terminal fact per child turn: the occurrence id is the execution.
        "tool_task_id": execution_id_text or contract.worker_id,
        "worker_id": contract.worker_id,
        "execution_id": execution_id_text,
        "status": outcome["status"],
        "execution_status": outcome["execution_status"],
        "reason": outcome["reason"],
        "action": contract.turn_kind,
        "subagent_type": contract.agent_type,
        "depth": contract.depth,
        "result_summary": {
            "status": outcome["status"],
            "content": content,
            "content_chars": len(content or ""),
        },
        "completed_at": datetime.now(UTC).isoformat(),
    }


__all__ = [
    "DEFAULT_FOREGROUND_WAIT_SECONDS",
    "MAX_FOREGROUND_WAIT_SECONDS",
    "WORKER_STATUS_CANCELLED",
    "WORKER_STATUS_COMPLETED",
    "WORKER_STATUS_FAILED",
    "WORKER_STATUS_PARTIAL",
    "WORKER_STATUS_PENDING",
    "WORKER_STATUS_RUNNING",
    "WORKER_STATUS_TIMEOUT",
    "WORKER_TERMINAL_STATUSES",
    "SubagentWorkerError",
    "WorkerCallerContext",
    "WorkerTurnReceipt",
    "WorkerView",
    "build_worker_background_ack",
    "build_worker_terminal_snapshot",
    "build_worker_tool_narrowing",
    "build_worker_turn_input",
    "cancel_worker",
    "capture_fork_snapshot",
    "count_active_worker_executions",
    "describe_execution_outcome",
    "describe_worker",
    "describe_worker_result",
    "describe_worker_surfaces",
    "compose_effort_ceiling",
    "compose_inherited_restrictions",
    "compose_max_turns_ceiling",
    "compose_model_ceiling",
    "compose_native_tools_ceiling",
    "narrow_frozen_contract_by_caller",
    "validate_worker_hooks",
    "list_worker_executions",
    "load_worker",
    "lock_worker_admission_scope",
    "mark_worker_turn_background",
    "message_worker",
    "resolve_parent_tool_names",
    "resolve_worker_caller",
    "resume_worker",
    "spawn_worker",
    "wait_for_worker_terminal",
]
