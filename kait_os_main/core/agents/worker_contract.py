"""Server-owned subagent worker contract.

A subagent worker is a durable child conversation of the calling AI: its own
``ChatSession`` (the *worker handle*), one ``ExecutionState`` per turn, and the
canonical transcript those executions write. What makes the worker different
from an ordinary turn is this contract. It is written by the server into the
execution's server-owned pipeline state at spawn/resume time and restored by
the runtime when the execution runs. The model never authors it: tool arguments
only name an approved agent type and a prompt.

The contract is the single authority for

    system_prompt   the agent definition body, replacing the processor's
    tool_narrowing  the immutable allow-list (see tool_exposure_narrowing)
    model / effort  invocation-local LLM overrides
    max_turns       recursion cap for one worker turn (truthful partial output)
    depth           nesting depth, so a worker can only spawn shallower workers
    fork_context    whether the parent transcript snapshot is inherited
    background      whether the parent is told via journal fact at terminal
    permission_mode narrowing-only tightening of the Owner decision (ask_all / deny_on_ask)
    hooks           declared-tool lifecycle hooks, run through the same gate, veto-only
    memory          scoped Corpus namespace the worker's corpus calls are confined to
    worktree        the git worktree the worker's shell/file cwd is bound to

It lives under ``REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY`` so request-editable
``metadata``/``filter_params`` can never impersonate it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.core.execution.tool_exposure_narrowing import (
    SERVER_OWNED_TOOL_NARROWING_KEY,
    ToolExposureNarrowing,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
)

SUBAGENT_WORKER_PIPELINE_KEY: Final[str] = "subagent_worker"
SUBAGENT_WORKER_CONTRACT_SCHEMA: Final[str] = "kait.subagent.worker.v1"
SUBAGENT_WORKER_EXECUTION_SOURCE: Final[str] = "subagent_worker"
SUBAGENT_ROOT_SESSION_INPUT_KEY: Final[str] = "subagent_root_session_id"
# Server-written parent transcript snapshot for `context: fork` workers
# (envelope from parent_session_snapshot_lifecycle). Lives on the execution
# input, not in caller-editable metadata; re-attached to every resumed turn.
# Same canonical key the delegation lifecycle owns (PARENT_SESSION_SNAPSHOT_INPUT_KEY),
# so Parent-history deletion scrubs a forked worker's copy through the same
# validate -> tombstone path instead of leaving a second truth behind.
SUBAGENT_FORK_SNAPSHOT_INPUT_KEY: Final[str] = "parent_session_snapshot"
SUBAGENT_TOOL_NAME: Final[str] = "subagent"
TOOL_NARROWING_OWNER: Final[str] = "subagent_worker"

DEFAULT_MAX_SPAWN_DEPTH: Final[int] = 3
DEFAULT_MAX_CONCURRENT_WORKERS: Final[int] = 20
MAX_SPAWN_DEPTH_HARD_CAP: Final[int] = 10
MAX_CONCURRENT_WORKERS_HARD_CAP: Final[int] = 100

WORKER_TURN_KIND_SPAWN: Final[str] = "spawn"
WORKER_TURN_KIND_RESUME: Final[str] = "resume"

# Vocabulary mirrored from core.agents.contracts on purpose: this module is
# imported on the plain chat path (stream ingress) and must not depend at
# import time on symbols an older loaded contracts module may lack
# (hot-reload skew). The definition parser and this contract are kept in
# step by test_subagent_worker_round7_contract.
SUPPORTED_AGENT_PERMISSION_MODES: Final[tuple[str, ...]] = ("ask_all", "deny_on_ask")
# A nested worker composes its own mode with every ancestor mode: both hold.
PERMISSION_MODE_COMPOSITE: Final[str] = "ask_all+deny_on_ask"


def compose_permission_modes(*modes: str | None) -> str | None:
    """Strictest composition of permission modes (never the weaker one)."""
    components: set[str] = set()
    for mode in modes:
        if not mode:
            continue
        for part in str(mode).split("+"):
            part = part.strip().lower()
            if part not in SUPPORTED_AGENT_PERMISSION_MODES:
                raise ValueError(f"unsupported worker permission_mode: {mode!r}")
            components.add(part)
    if not components:
        return None
    if components == set(SUPPORTED_AGENT_PERMISSION_MODES):
        return PERMISSION_MODE_COMPOSITE
    return next(iter(components))
AGENT_HOOK_EVENTS: Final[tuple[str, ...]] = ("PreToolUse", "PostToolUse", "Stop")
AGENT_MEMORY_SCOPES: Final[tuple[str, ...]] = ("user", "project", "local")

# Root of every worker memory namespace inside the caller AI's Corpus VFS.
WORKER_MEMORY_NAMESPACE_ROOT: Final[str] = "/memory/agents"
WORKTREE_STATE_PROVISIONED: Final[str] = "provisioned"
WORKTREE_STATE_PRESERVED: Final[str] = "preserved"
WORKTREE_STATE_REMOVED: Final[str] = "removed"
WORKTREE_STATES: Final[frozenset[str]] = frozenset(
    {WORKTREE_STATE_PROVISIONED, WORKTREE_STATE_PRESERVED, WORKTREE_STATE_REMOVED}
)


class SubagentWorkerContractError(ValueError):
    """The worker contract is missing or malformed where it is required."""


def _uuid_text(value: Any, *, field: str) -> str:
    if isinstance(value, UUID):
        return str(value)
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} is required")
    try:
        return str(UUID(text))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a UUID") from exc


def select_declared_hooks(
    hooks: Mapping[str, Any] | None,
    event: str,
    tool_name: str | None = None,
) -> list[dict[str, Any]]:
    """Normalized hook entries for ``event`` whose matcher fully matches ``tool_name``.

    ``tool_name=None`` (Stop) selects every entry for the event. Shared by every
    hook source (subagent worker contracts, processor hook policy).
    """
    import re

    entries = (hooks or {}).get(event) or []
    if not entries:
        return []
    if tool_name is None:
        return [dict(entry) for entry in entries]
    name = str(tool_name or "").strip()
    selected: list[dict[str, Any]] = []
    for entry in entries:
        matcher = entry.get("matcher")
        if matcher in (None, ""):
            selected.append(dict(entry))
            continue
        try:
            if re.fullmatch(str(matcher), name):
                selected.append(dict(entry))
        except re.error:
            continue
    return selected


class SubagentWorkerContract(BaseModel):
    """Frozen, JSON-round-trippable worker contract."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_version: str = Field(default=SUBAGENT_WORKER_CONTRACT_SCHEMA, alias="schema")
    worker_id: str
    turn_kind: str = WORKER_TURN_KIND_SPAWN
    agent_type: str
    source_kind: str
    parent_session_id: str
    # The top-level conversation this worker tree hangs off. Equals
    # parent_session_id for depth 1; inherited unchanged by nested workers.
    # Concurrency limits are scoped to this root, not to all of a user's work.
    root_session_id: str | None = None
    # Every session above this worker, root first, parent last. Tool
    # authorization resolves against all of them ("only narrow"): an ancestor
    # deny/ask survives into the child even though the child session's own
    # authorization document starts empty.
    ancestor_session_ids: list[str] = Field(default_factory=list)
    parent_execution_id: str
    parent_ai_instance_id: str
    parent_tool_call_id: str | None = None
    parent_processor_id: str | None = None
    # Exact graph node of the invoking processor (a ProcessorUnit may appear in
    # several nodes with different local config/caps; the worker binds to the
    # occurrence that called it).
    parent_node_id: str | None = None
    depth: int = 1
    max_depth: int = DEFAULT_MAX_SPAWN_DEPTH
    # Frozen lineage quota: every new execution of this worker tree (spawn,
    # resume, message-resume) is admitted against it under the root lock.
    max_concurrent_workers: int = DEFAULT_MAX_CONCURRENT_WORKERS
    system_prompt: str
    tool_narrowing: dict[str, Any]
    model: str | None = None
    effort: str | int | None = None
    max_turns: int | None = None
    fork_context: bool = False
    background: bool = False
    skills_preload: list[str] = Field(default_factory=list)
    # Spawn-time receipts for preloaded Skill bodies: name, source, digest,
    # chars. The runtime reloads each body from its source and refuses a
    # digest mismatch (see services/execution/subagent_worker_skills.py).
    skills_preload_receipts: list[dict[str, Any]] = Field(default_factory=list)
    # Connector action scopes: None = no connector-specific restriction beyond
    # tool narrowing; a list = the worker may only reach these exact
    # (connector, tool, action) targets, enforced on the prepared target.
    connector_scopes: list[dict[str, Any]] | None = None
    # Provider-native tool routes (web search/fetch, code execution, computer,
    # text editor, tool search, memory, bash, file search, maps, url context).
    # None = inherit the parent's provider config unchanged (definition omitted
    # `tools`); a list = only these capability names stay enabled, everything
    # else in the provider-native catalog is switched off on the local copy.
    native_tools: list[str] | None = None
    # permissionMode, narrowing only. None = Owner decisions unchanged;
    # "ask_all" = every Owner ALLOW becomes ASK; "deny_on_ask" = every Owner
    # ASK becomes DENY. Applied by the executor gate on the hydrated snapshot
    # (policy_source "subagent_worker_permission_mode"); a deny never softens.
    permission_mode: str | None = None
    # Declared-tool lifecycle hooks {event: [{matcher, tool, args}]}. Every hook
    # tool is admitted by tool_narrowing (checked at spawn) and runs through the
    # same executor gate as the worker's own calls. PreToolUse may veto; the
    # others observe. Hooks never run for hook calls (no recursion).
    hooks: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    # memory: {"scope": user|project|local, "namespace": "/memory/agents/<type>[/...]",
    # "agent_type": ...}. When set, every corpus call of the worker is confined
    # to the namespace by the Corpus handler ACL; it grants no tool.
    memory: dict[str, Any] | None = None
    # isolation: worktree. {"repo_root", "path", "branch", "base_ref", "state",
    # "created_at"}: the git worktree the worker's shell cwd / project mount is
    # bound to. Persisted here so resume/restart reuse the same checkout.
    worktree: dict[str, Any] | None = None
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    @field_validator("permission_mode", mode="before")
    @classmethod
    def _check_permission_mode(cls, value: Any) -> str | None:
        if value in (None, ""):
            return None
        return compose_permission_modes(str(value))

    @field_validator("hooks", mode="before")
    @classmethod
    def _check_hooks(cls, value: Any) -> dict[str, list[dict[str, Any]]]:
        if not value:
            return {}
        from kait_os_main.core.agents.contracts import normalize_agent_hooks

        normalized = normalize_agent_hooks(value)
        for event in normalized:
            if event not in AGENT_HOOK_EVENTS:
                raise ValueError(f"unsupported hook event: {event!r}")
        return normalized

    @field_validator("memory", mode="before")
    @classmethod
    def _check_memory(cls, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("worker memory must be an object")
        scope = str(value.get("scope") or "").strip().lower()
        if scope not in AGENT_MEMORY_SCOPES:
            raise ValueError(f"worker memory scope must be one of {', '.join(AGENT_MEMORY_SCOPES)}")
        namespace = "/" + str(value.get("namespace") or "").strip().replace("\\", "/").strip("/")
        if not namespace.startswith(WORKER_MEMORY_NAMESPACE_ROOT + "/") or ".." in namespace.split("/"):
            raise ValueError(f"worker memory namespace must live under {WORKER_MEMORY_NAMESPACE_ROOT}/")
        agent_type = str(value.get("agent_type") or "").strip()
        if not agent_type:
            raise ValueError("worker memory requires agent_type")
        return {"scope": scope, "namespace": namespace, "agent_type": agent_type}

    @field_validator("worktree", mode="before")
    @classmethod
    def _check_worktree(cls, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("worker worktree must be an object")
        normalized: dict[str, Any] = {}
        for key in ("repo_root", "path", "branch", "base_ref"):
            text = str(value.get(key) or "").strip()
            if not text:
                raise ValueError(f"worker worktree requires {key}")
            normalized[key] = text
        state = str(value.get("state") or WORKTREE_STATE_PROVISIONED).strip().lower()
        if state not in WORKTREE_STATES:
            raise ValueError(f"unsupported worktree state: {state!r}")
        normalized["state"] = state
        normalized["created_at"] = str(value.get("created_at") or datetime.now(UTC).isoformat())
        for key in ("reprovisioned_at", "settled_at", "owner_worker_id"):
            if value.get(key):
                normalized[key] = str(value.get(key))
        if value.get("reclaimed_by_last_borrower"):
            # The owning worker was terminal and the LAST nested borrower
            # settled its checkout on its behalf; a resume must see that.
            normalized["reclaimed_by_last_borrower"] = True
        last_receipt = value.get("last_receipt")
        if isinstance(last_receipt, Mapping):
            normalized["last_receipt"] = {str(k): v for k, v in last_receipt.items()}
        return normalized

    def permission_mode_digest(self) -> str:
        import hashlib
        import json

        payload = json.dumps(
            {"worker_id": self.worker_id, "permission_mode": self.permission_mode},
            sort_keys=True,
            separators=(",", ":"),
        )
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def tighten_decision(self, decision: str) -> str:
        """Owner decision -> worker decision under permission_mode (never softer).

        Components apply in strictness order so a composite mode holds both:
        ask_all turns allow into ask, then deny_on_ask turns ask into deny.
        """
        current = str(decision or "").strip().lower()
        modes = set(str(self.permission_mode or "").split("+")) if self.permission_mode else set()
        if "ask_all" in modes and current == "allow":
            current = "ask"
        if "deny_on_ask" in modes and current == "ask":
            current = "deny"
        return current

    def hooks_for(self, event: str, tool_name: str | None = None) -> list[dict[str, Any]]:
        """Declared hooks for ``event`` whose matcher admits ``tool_name`` (Stop ignores the name)."""
        return select_declared_hooks(self.hooks, event, tool_name)

    @property
    def worktree_path(self) -> str | None:
        if not self.worktree:
            return None
        return str(self.worktree.get("path") or "") or None

    def with_worktree(self, worktree: Mapping[str, Any] | None) -> "SubagentWorkerContract":
        return self.model_copy(update={"worktree": dict(worktree) if worktree is not None else None})

    @field_validator("schema_version")
    @classmethod
    def _check_schema(cls, value: str) -> str:
        if value != SUBAGENT_WORKER_CONTRACT_SCHEMA:
            raise ValueError(f"unsupported subagent worker contract schema: {value!r}")
        return value

    @field_validator("worker_id", "parent_session_id", "parent_execution_id", "parent_ai_instance_id", mode="before")
    @classmethod
    def _coerce_uuid_text(cls, value: Any, info: Any) -> str:
        return _uuid_text(value, field=str(info.field_name))

    @field_validator("root_session_id", mode="before")
    @classmethod
    def _coerce_root_session(cls, value: Any) -> str | None:
        if value in (None, ""):
            return None
        return _uuid_text(value, field="root_session_id")

    @field_validator("ancestor_session_ids", mode="before")
    @classmethod
    def _coerce_ancestors(cls, value: Any) -> list[str]:
        if value in (None, ""):
            return []
        if not isinstance(value, (list, tuple)):
            raise ValueError("ancestor_session_ids must be a list")
        return [_uuid_text(item, field="ancestor_session_ids") for item in value]

    @property
    def effective_root_session_id(self) -> str:
        return self.root_session_id or self.parent_session_id

    @property
    def effective_ancestor_session_ids(self) -> list[str]:
        """Root -> ... -> direct parent, always ending with the parent session."""
        chain = [item for item in self.ancestor_session_ids if item != self.parent_session_id]
        return [*chain, self.parent_session_id]

    @field_validator("turn_kind")
    @classmethod
    def _check_turn_kind(cls, value: str) -> str:
        if value not in {WORKER_TURN_KIND_SPAWN, WORKER_TURN_KIND_RESUME}:
            raise ValueError(f"unsupported worker turn kind: {value!r}")
        return value

    @field_validator("system_prompt")
    @classmethod
    def _check_system_prompt(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("worker system_prompt must not be empty")
        return text

    @field_validator("depth")
    @classmethod
    def _check_depth(cls, value: int) -> int:
        if value < 1:
            raise ValueError("worker depth starts at 1")
        return value

    @field_validator("max_depth")
    @classmethod
    def _check_max_depth(cls, value: int) -> int:
        if value < 1 or value > MAX_SPAWN_DEPTH_HARD_CAP:
            raise ValueError(f"max_depth must be within 1..{MAX_SPAWN_DEPTH_HARD_CAP}")
        return value

    @field_validator("max_concurrent_workers")
    @classmethod
    def _check_max_concurrent_workers(cls, value: int) -> int:
        if value < 1 or value > MAX_CONCURRENT_WORKERS_HARD_CAP:
            raise ValueError(f"max_concurrent_workers must be within 1..{MAX_CONCURRENT_WORKERS_HARD_CAP}")
        return value

    @field_validator("connector_scopes", mode="before")
    @classmethod
    def _coerce_connector_scopes(cls, value: Any) -> list[dict[str, Any]] | None:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("connector_scopes must be a list or null")
        scopes: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, Mapping):
                raise ValueError("connector scope entries must be objects")
            connector = str(item.get("connector") or "").strip()
            capabilities = item.get("capabilities")
            tools = item.get("tools")
            actions = item.get("actions") or []
            if not connector:
                raise ValueError("connector scope requires connector")
            if not isinstance(capabilities, (list, tuple)) or not capabilities:
                raise ValueError("connector scope requires a non-empty capabilities list")
            if not isinstance(tools, (list, tuple)) or not tools:
                raise ValueError("connector scope requires the executable tools its capabilities map to")
            if not isinstance(actions, (list, tuple)):
                raise ValueError("connector scope actions must be a list")
            instance = item.get("connector_instance_id")
            scopes.append(
                {
                    "connector": connector,
                    "connector_instance_id": _uuid_text(instance, field="connector_instance_id") if instance else None,
                    # Declared catalog capability ids (what the owner approved).
                    "capabilities": sorted({str(cap).strip().lower() for cap in capabilities if str(cap).strip()}),
                    # Executable tool names those capabilities resolve to.
                    "tools": sorted({str(tool).strip().lower() for tool in tools if str(tool).strip()}),
                    # Optional within-tool action restriction for action-union tools.
                    "actions": sorted({str(action).strip().lower() for action in actions if str(action).strip()}),
                    "readiness_state": item.get("readiness_state"),
                }
            )
        return scopes

    def connector_scope_digest(self) -> str:
        import hashlib
        import json

        payload = json.dumps(self.connector_scopes or [], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def admits_connector_target(
        self,
        *,
        connector_instance_id: str | None,
        tool_name: str,
        action: str | None,
        connector_id: str | None = None,
    ) -> bool:
        """Prepared-target check: exact connector + tool + capability, no aliases.

        A call is connector-bound when the prepared snapshot names a connector
        instance OR the tool manual itself is registered under a connector
        (``metadata.connector_id`` on fixed-function tools such as
        ``gmail_get_profile``). Either way the worker must hold a scope for that
        connector whose declared capability covers the executable tool: for an
        action-union tool the prepared ``action`` must be a declared capability;
        for a fixed-function tool the tool name itself must be one.
        """
        if self.connector_scopes is None:
            return True
        instance = str(connector_instance_id or "").strip().lower()
        connector = str(connector_id or "").strip().lower()
        if not instance and not connector:
            # Not a connector-bound call: tool narrowing governs it.
            return True
        tool = str(tool_name or "").strip().lower()
        wanted_action = str(action or "").strip().lower()
        for scope in self.connector_scopes:
            scope_connector = str(scope.get("connector") or "").strip().lower()
            scope_instance = str(scope.get("connector_instance_id") or "").strip().lower()
            if connector and scope_connector != connector:
                continue
            if instance and scope_instance and scope_instance != instance:
                continue
            if instance and not scope_instance:
                # Instance-bound call against a scope whose authenticated
                # profile binding resolved no instance at spawn: the target
                # instance cannot be the one the owner approved. Unverifiable
                # never admits, whatever the manual says about the connector.
                continue
            # The executable tool must be one a declared capability resolves to.
            if tool not in (scope.get("tools") or []):
                continue
            # Optional within-tool restriction applies only when the prepared
            # target actually carries an action (action-union tools).
            restricted_actions = scope.get("actions") or []
            if wanted_action and restricted_actions and wanted_action not in restricted_actions:
                continue
            return True
        return False

    @field_validator("native_tools", mode="before")
    @classmethod
    def _coerce_native_tools(cls, value: Any) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("native_tools must be a list or null")
        return sorted({str(item).strip().lower() for item in value if str(item).strip()})

    @field_validator("model", mode="before")
    @classmethod
    def _coerce_model(cls, value: Any) -> str | None:
        text = str(value or "").strip()
        if not text or text.lower() == "inherit":
            # Claude Code `model: inherit` == no override: the parent's model wins.
            return None
        return text

    @field_validator("max_turns")
    @classmethod
    def _check_max_turns(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if value < 1:
            raise ValueError("max_turns must be a positive integer")
        return value

    @field_validator("tool_narrowing", mode="before")
    @classmethod
    def _check_tool_narrowing(cls, value: Any) -> dict[str, Any]:
        narrowing = ToolExposureNarrowing.from_payload(value)
        if narrowing is None:
            raise ValueError("worker tool_narrowing is required")
        return narrowing.to_payload()

    @property
    def narrowing(self) -> ToolExposureNarrowing:
        narrowing = ToolExposureNarrowing.from_payload(self.tool_narrowing)
        assert narrowing is not None  # validated on construction
        return narrowing

    @property
    def may_spawn_nested(self) -> bool:
        return self.depth < self.max_depth and self.narrowing.admits(SUBAGENT_TOOL_NAME)

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    def with_turn(
        self,
        *,
        turn_kind: str,
        parent_execution_id: Any,
        parent_tool_call_id: str | None,
        parent_processor_id: str | None,
        background: bool,
        tool_narrowing: Mapping[str, Any] | None = None,
        parent_node_id: str | None = None,
    ) -> "SubagentWorkerContract":
        """A resumed worker keeps its identity/policy but reports to the new parent turn.

        ``tool_narrowing`` may only *shrink* the frozen allow-list (the caller's
        current executable tools intersected with it); a wider payload is refused.
        """
        update: dict[str, Any] = {
            "turn_kind": turn_kind,
            "parent_execution_id": _uuid_text(parent_execution_id, field="parent_execution_id"),
            "parent_tool_call_id": parent_tool_call_id,
            "parent_processor_id": parent_processor_id,
            "parent_node_id": parent_node_id if parent_node_id is not None else self.parent_node_id,
            "background": bool(background),
            "created_at": datetime.now(UTC).isoformat(),
        }
        if tool_narrowing is not None:
            candidate = ToolExposureNarrowing.from_payload(tool_narrowing)
            if candidate is None:
                raise ValueError("tool_narrowing must be a narrowing payload")
            frozen = self.narrowing
            widened = [name for name in candidate.allowed if not frozen.admits(name)]
            if widened:
                raise ValueError(f"resume may not widen the frozen tool narrowing: {', '.join(widened)}")
            update["tool_narrowing"] = candidate.to_payload()
        return self.model_copy(update=update)


def embed_worker_contract(input_data: Mapping[str, Any] | None, contract: SubagentWorkerContract) -> dict[str, Any]:
    """Return a copy of ``input_data`` carrying the contract in server-owned state."""
    data: dict[str, Any] = dict(input_data or {})
    server_owned = data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if server_owned is None:
        server_owned = {}
    elif not isinstance(server_owned, Mapping):
        raise SubagentWorkerContractError("server-owned pipeline state must be an object")
    else:
        server_owned = dict(server_owned)
    if SUBAGENT_WORKER_PIPELINE_KEY in server_owned:
        raise SubagentWorkerContractError("execution input already carries a subagent worker contract")
    server_owned[SUBAGENT_WORKER_PIPELINE_KEY] = contract.to_payload()
    data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned
    data["source"] = SUBAGENT_WORKER_EXECUTION_SOURCE
    # Flat, server-written copy so the per-root concurrency count is one
    # indexed JSON predicate instead of a nested path.
    data[SUBAGENT_ROOT_SESSION_INPUT_KEY] = contract.effective_root_session_id
    return data


def extract_worker_contract_from_input_data(input_data: Any) -> SubagentWorkerContract | None:
    """Restore the contract from persisted execution input. Malformed -> error."""
    if not isinstance(input_data, Mapping):
        return None
    server_owned = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if server_owned is None:
        return None
    if not isinstance(server_owned, Mapping):
        raise SubagentWorkerContractError("server-owned pipeline state must be an object")
    payload = server_owned.get(SUBAGENT_WORKER_PIPELINE_KEY)
    if payload is None:
        return None
    try:
        return SubagentWorkerContract.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError or ValueError
        raise SubagentWorkerContractError(f"invalid subagent worker contract: {exc}") from exc


def extract_worker_contract_from_pipeline_state(pipeline_state: Any) -> SubagentWorkerContract | None:
    if not isinstance(pipeline_state, Mapping):
        return None
    payload = pipeline_state.get(SUBAGENT_WORKER_PIPELINE_KEY)
    if payload is None:
        return None
    if isinstance(payload, SubagentWorkerContract):
        return payload
    try:
        return SubagentWorkerContract.model_validate(payload)
    except Exception as exc:
        raise SubagentWorkerContractError(f"invalid subagent worker contract in pipeline state: {exc}") from exc


def is_subagent_worker_input(input_data: Any) -> bool:
    if not isinstance(input_data, Mapping):
        return False
    if str(input_data.get("source") or "").strip() != SUBAGENT_WORKER_EXECUTION_SOURCE:
        return False
    try:
        return extract_worker_contract_from_input_data(input_data) is not None
    except SubagentWorkerContractError:
        return False


def inherit_worker_contract_for_continuation(
    parent_input_data: Any,
    continuation_input_data: dict[str, Any],
) -> dict[str, Any]:
    """Carry a worker parent's server-owned scope into its continuation execution.

    A background fact (nested child terminal, shell task, ...) that lands after
    a *worker* turn ended schedules a continuation on the worker's own session.
    Without this the continuation would run as the full parent AI: whole graph,
    parent context, parent authority. The contract, lineage keys and fork
    snapshot are copied verbatim; the continuation is not a new admission.
    """
    try:
        contract = extract_worker_contract_from_input_data(parent_input_data)
    except SubagentWorkerContractError:
        raise
    if contract is None:
        return continuation_input_data
    data = embed_worker_contract(continuation_input_data, contract)
    if (
        isinstance(parent_input_data, Mapping)
        and SUBAGENT_FORK_SNAPSHOT_INPUT_KEY in parent_input_data
        and SUBAGENT_FORK_SNAPSHOT_INPUT_KEY not in data
    ):
        data[SUBAGENT_FORK_SNAPSHOT_INPUT_KEY] = parent_input_data[SUBAGENT_FORK_SNAPSHOT_INPUT_KEY]
    # The continuation is the worker's next turn, not a fresh human turn.
    data["source"] = SUBAGENT_WORKER_EXECUTION_SOURCE
    data.setdefault("metadata", {})
    if isinstance(data["metadata"], dict):
        data["metadata"]["subagent_worker_continuation"] = {
            "worker_id": contract.worker_id,
            "depth": contract.depth,
            "continued_from": str(continuation_input_data.get("source") or ""),
        }
    return data


def project_worker_contract_into_pipeline_state(
    pipeline_state: dict[str, Any],
    contract: SubagentWorkerContract,
) -> None:
    """Expose the contract and its narrowing to runtime gates via pipeline state."""
    pipeline_state[SUBAGENT_WORKER_PIPELINE_KEY] = contract.to_payload()
    pipeline_state[SERVER_OWNED_TOOL_NARROWING_KEY] = contract.narrowing.to_payload()


__all__ = [
    "DEFAULT_MAX_CONCURRENT_WORKERS",
    "DEFAULT_MAX_SPAWN_DEPTH",
    "MAX_CONCURRENT_WORKERS_HARD_CAP",
    "MAX_SPAWN_DEPTH_HARD_CAP",
    "SUBAGENT_FORK_SNAPSHOT_INPUT_KEY",
    "SUBAGENT_ROOT_SESSION_INPUT_KEY",
    "SUBAGENT_TOOL_NAME",
    "SUBAGENT_WORKER_CONTRACT_SCHEMA",
    "SUBAGENT_WORKER_EXECUTION_SOURCE",
    "SUBAGENT_WORKER_PIPELINE_KEY",
    "TOOL_NARROWING_OWNER",
    "WORKER_MEMORY_NAMESPACE_ROOT",
    "WORKER_TURN_KIND_RESUME",
    "WORKER_TURN_KIND_SPAWN",
    "WORKTREE_STATE_PRESERVED",
    "WORKTREE_STATE_PROVISIONED",
    "WORKTREE_STATE_REMOVED",
    "PERMISSION_MODE_COMPOSITE",
    "SubagentWorkerContract",
    "SubagentWorkerContractError",
    "compose_permission_modes",
    "embed_worker_contract",
    "extract_worker_contract_from_input_data",
    "extract_worker_contract_from_pipeline_state",
    "inherit_worker_contract_for_continuation",
    "is_subagent_worker_input",
    "project_worker_contract_into_pipeline_state",
]
