"""Expose a processor's hard-bound KAIT UTCP tools to Codex as dynamic tools.

Codex app-server has no in-process MCP equivalent for a host-owned tool set, so
the exposure surface is its **dynamic tools** contract (experimental, 0.178.0):

- ``thread/start.dynamicTools`` declares ``DynamicToolSpec`` entries (``function``
  form) — name, description, inputSchema.
- When the model calls one, app-server emits ``item/started`` (``dynamicToolCall``)
  and sends the server->client request ``item/tool/call``.
- The client answers with ``DynamicToolCallResponse``:
  ``{contentItems: [{type: "inputText", text}], success}``.

Every call runs through the shared ``RuntimeToolGate`` (provider
``"codex_harness"``), so allow-list, Owner authorization, approval policy, locks,
hooks, timeout, tool-barrier journal rows and the in-place approval wait are the
same as for any other KAIT tool call.

Codex's own approval requests (command/file change/permissions) are answered
fail-closed here: this harness has no approval-card bridge yet, and the default
``approval_policy="never"`` plus ``sandbox="read-only"`` keeps them from arising.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from ..harness.tool_exposure import (
    exposed_tool_names,
    input_schema_for,
    outcome_text,
    resolve_manuals,
    run_gated_call,
)

logger = logging.getLogger(__name__)

# Names Codex reserves for its own built-in tools. A dynamic tool with one of
# these names would shadow (or be shadowed by) a built-in, so the exposed name
# is prefixed and mapped back to the real UTCP tool name at call time.
CODEX_BUILTIN_TOOL_NAMES = frozenset(
    {
        "shell",
        "exec",
        "unified_exec",
        "write_stdin",
        "read_file",
        "write_file",
        "apply_patch",
        "grep",
        "glob",
        "web_search",
        "update_plan",
        "view_image",
        "request_user_input",
        "list_mcp_resources",
        "read_mcp_resource",
    }
)
_RESERVED_PREFIX = "kait_"

# Server requests this harness declines fail-closed when no durable approval
# relay is available. Shapes are the documented response schemas for
# codex-cli 0.178.0.
_APPROVAL_DECLINED: dict[str, dict[str, Any]] = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}},
    "applyPatchApproval": {"decision": "denied"},
    "execCommandApproval": {"decision": "denied"},
}

# The card label each approval request is shown under.
_APPROVAL_KINDS: dict[str, str] = {
    "item/commandExecution/requestApproval": "command",
    "item/fileChange/requestApproval": "file_change",
    "item/permissions/requestApproval": "permissions",
    "applyPatchApproval": "patch",
    "execCommandApproval": "command",
}
_APPROVAL_RISK_LEVEL = "high"


def exposed_tool_name(tool_name: str) -> str:
    """The name Codex sees for a bound KAIT tool."""
    if tool_name in CODEX_BUILTIN_TOOL_NAMES:
        return f"{_RESERVED_PREFIX}{tool_name}"
    return tool_name


class CodexDynamicToolBridge:
    """One processor execution's KAIT tool exposure over Codex dynamic tools."""

    def __init__(
        self,
        *,
        processor: Any,
        processor_config: Mapping[str, Any],
        context: Mapping[str, Any],
        step: Any,
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        gate_factory: Callable[..., Any] | None = None,
        item_lookup: Callable[[str], Any] | None = None,
    ) -> None:
        self.processor = processor
        self.processor_config = dict(processor_config or {})
        self.context = context
        self.step = int(step or 1)
        self._emit = emit
        self._gate_factory = gate_factory
        self._gate: Any | None = None
        self._item_lookup = item_lookup
        self._approval_iteration = 0
        self._recursion_state: Any | None = None
        self.processor_name = str(getattr(processor, "name", None) or "Codex harness")
        self.manuals = resolve_manuals(exposed_tool_names(processor)) if processor is not None else {}
        self._exposed_to_real: dict[str, str] = {
            exposed_tool_name(name): name for name in self.manuals
        }
        self._real_to_exposed: dict[str, str] = {
            real: exposed for exposed, real in self._exposed_to_real.items()
        }

    # -- exposure ---------------------------------------------------------

    @property
    def exposed(self) -> list[str]:
        """Real UTCP tool names that are exposed to the harness."""
        return list(self.manuals)

    def specs(self) -> list[dict[str, Any]]:
        """``thread/start.dynamicTools`` entries for the bound tools."""
        specs: list[dict[str, Any]] = []
        for real_name, manual in self.manuals.items():
            description = str(manual.get("description") or manual.get("display_name") or real_name)
            specs.append(
                {
                    "type": "function",
                    "name": exposed_tool_name(real_name),
                    "description": description,
                    "inputSchema": input_schema_for(manual),
                }
            )
        return specs

    # -- server requests --------------------------------------------------

    async def handle_server_request(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """Answer one app-server -> client request."""
        if method == "item/tool/call":
            return await self._handle_tool_call(params)
        if method in _APPROVAL_DECLINED:
            relayed = await self._relay_approval(method, params)
            if relayed is not None:
                return relayed
            logger.warning(
                "[CodexDynamicToolBridge] Declining Codex approval request fail-closed: %s",
                method,
            )
            return dict(_APPROVAL_DECLINED[method])
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        raise RuntimeError(f"Unsupported Codex server request: {method}")

    # -- approval relay ---------------------------------------------------

    async def _relay_approval(self, method: str, params: Mapping[str, Any]) -> dict[str, Any] | None:
        """Ask the Owner through the ordinary KAIT approval card.

        Codex asks for approval with a server->client *request*, the opposite
        direction to a KAIT tool call. The wait is admitted against the
        execution's durable transition and published through the HITL registry,
        so the Owner resolves it on the same card and through the same
        ``/hitl/resolve`` path as any other approval. Returns None when this
        execution has no durable identity to admit the wait against — the
        caller then answers fail-closed.
        """
        identity = _approval_identity(self.context)
        if identity is None:
            return None
        from kait_os_main.core.execution.processor_types.mixins.recursion.loop_hitl_impl import (
            run_external_approval_wait,
        )
        from kait_os_main.core.execution.processor_types.mixins.recursion.state import RecursionState

        self._approval_iteration += 1
        iteration = self._approval_iteration
        item_id = str(params.get("itemId") or params.get("callId") or "") or f"codex_approval_{iteration}"
        tool_name = f"codex_{_APPROVAL_KINDS.get(method, 'approval')}"
        item = self._item_lookup(item_id) if self._item_lookup is not None else None
        context = {
            "tool_name": tool_name,
            "tool_args": _approval_args(method, params, item),
            "tool_call_id": item_id,
            "reason": _approval_reason(method, params),
            "risk_level": _APPROVAL_RISK_LEVEL,
            "interrupt_type": "approval",
            "questions": None,
        }
        if self._recursion_state is None:
            self._recursion_state = RecursionState(
                session_id=identity["session_id"] or "", processor_name=self.processor_name
            )
        try:
            decision = await run_external_approval_wait(
                context=context,
                recursion_state=self._recursion_state,
                session_id_str=identity["session_id"],
                user_id_str=identity["user_id"],
                ai_instance_id_str=identity["ai_instance_id"],
                execution_id_str=identity["execution_id"],
                turn_id_str=identity["turn_id"],
                unit_of_work=identity["unit_of_work"],
                processor_config=self.processor_config,
                step=self.step,
                iteration=iteration,
                emit=self._emit,
            )
        except Exception as exc:  # fail closed: an unadmitted wait must not approve
            logger.error(
                "[CodexDynamicToolBridge] Approval relay failed, declining fail-closed: %s: %s",
                method,
                str(exc)[:300],
            )
            return None
        approved = bool(decision is not None and getattr(decision, "approved", False))
        return _approval_response(method, params, approved=approved)

    async def _handle_tool_call(self, params: Mapping[str, Any]) -> dict[str, Any]:
        exposed = str(params.get("tool") or "")
        real_name = self._exposed_to_real.get(exposed)
        if real_name is None:
            return _tool_response(f"Unknown KAIT tool: {exposed}", success=False)
        args = _arguments(params.get("arguments"))
        outcome = await run_gated_call(self._runtime_gate(), real_name, args, self._emit)
        if outcome is None:
            return _tool_response("Tool call produced no result", success=False)
        text = outcome_text(outcome)
        if outcome.kind == "ok":
            return _tool_response(text or "ok", success=True)
        return _tool_response(text or outcome.kind, success=False)

    # -- execution --------------------------------------------------------

    def _runtime_gate(self) -> Any:
        if self._gate is None:
            if self._gate_factory is not None:
                self._gate = self._gate_factory(
                    processor=self.processor,
                    processor_config=self.processor_config,
                    context=self.context,
                    manuals=self.manuals,
                    step=self.step,
                )
            else:
                from kait_os_main.core.execution.processor_types.mixins.recursion.runtime_tool_gate import (
                    RuntimeToolGate,
                )

                self._gate = RuntimeToolGate(
                    processor=self.processor,
                    processor_config=self.processor_config,
                    context=self.context,
                    manuals=self.manuals,
                    step=self.step,
                    provider="codex_harness",
                )
        return self._gate


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        import json

        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _approval_identity(context: Mapping[str, Any]) -> dict[str, Any] | None:
    """The durable execution identity an approval wait must be admitted against."""
    pipeline_state = context.get("pipeline_state")
    pipeline_state = pipeline_state if isinstance(pipeline_state, dict) else {}
    execution_context = pipeline_state.get("_execution_context")
    execution_id = _text(getattr(execution_context, "execution_id", None))
    session_id = _text(context.get("session_id"))
    user = context.get("user")
    user_id = _text(getattr(user, "user_id", None))
    ai_instance_id = _text(context.get("ai_instance_id"))
    unit_of_work = context.get("unit_of_work")
    if not all((execution_id, session_id, user_id, ai_instance_id)) or unit_of_work is None:
        return None
    try:
        from kait_os_main.core.execution.processor_types.llm.execution import LLMExecutionFlowMixin

        turn_id = _text(LLMExecutionFlowMixin._resolve_stream_turn_identity(pipeline_state))
    except Exception:
        turn_id = None
    if turn_id is None:
        return None
    return {
        "execution_id": execution_id,
        "session_id": session_id,
        "user_id": user_id,
        "ai_instance_id": ai_instance_id,
        "turn_id": turn_id,
        "unit_of_work": unit_of_work,
    }


def _approval_args(method: str, params: Mapping[str, Any], item: Any) -> dict[str, Any]:
    """The arguments the approval card shows for one Codex approval request."""
    kind = _APPROVAL_KINDS.get(method, "approval")
    if kind == "command":
        args: dict[str, Any] = {"command": params.get("command")}
        if params.get("cwd"):
            args["cwd"] = params.get("cwd")
        if params.get("commandActions"):
            args["command_actions"] = params.get("commandActions")
        if params.get("availableDecisions"):
            args["available_decisions"] = params.get("availableDecisions")
        return args
    if kind == "file_change":
        args = {"item_id": params.get("itemId")}
        if params.get("grantRoot"):
            args["grant_root"] = params.get("grantRoot")
        if isinstance(item, Mapping) and item.get("changes") is not None:
            args["changes"] = item.get("changes")
        return args
    if kind == "permissions":
        return {
            "permissions": params.get("permissions"),
            "cwd": params.get("cwd"),
        }
    if kind == "patch":
        changes = params.get("fileChanges")
        return {
            "files": sorted(changes) if isinstance(changes, Mapping) else [],
            "grant_root": params.get("grantRoot"),
        }
    return {"command": params.get("command"), "cwd": params.get("cwd")}


def _approval_reason(method: str, params: Mapping[str, Any]) -> str:
    reason = params.get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    kind = _APPROVAL_KINDS.get(method, "approval")
    if kind == "command":
        return "Codex wants to run a command outside the sandbox policy."
    if kind == "file_change":
        return "Codex wants to apply file changes outside the sandbox policy."
    if kind == "permissions":
        return "Codex requests additional permissions for this turn."
    return "Codex requests approval for an action outside the sandbox policy."


def _approval_response(method: str, params: Mapping[str, Any], *, approved: bool) -> dict[str, Any]:
    """Map the Owner decision onto the request's documented response shape."""
    if method in ("applyPatchApproval", "execCommandApproval"):
        # Legacy review vocabulary: approved / denied.
        return {"decision": "approved" if approved else "denied"}
    if method == "item/permissions/requestApproval":
        if not approved:
            return {"permissions": {}}
        requested = params.get("permissions")
        return {"permissions": dict(requested) if isinstance(requested, Mapping) else {}}
    # Modern approval decisions: accept / decline.
    return {"decision": "accept" if approved else "decline"}


def _tool_response(text: str, *, success: bool) -> dict[str, Any]:
    return {"contentItems": [{"type": "inputText", "text": text}], "success": bool(success)}


__all__ = [
    "CODEX_BUILTIN_TOOL_NAMES",
    "CodexDynamicToolBridge",
    "exposed_tool_name",
]
