"""Expose a processor's hard-bound KAIT UTCP tools to a harness loop over in-process MCP.

A harness owns its own agent loop, so KAIT's context builder and UTCP mirroring do
not run for it. The tools a processor is bound to still have to be reachable from
that loop, and they must stay behind KAIT's own gate: allow-list, Owner
authorization, approval policy, locks, hooks, timeout, tool-barrier journal rows
and the in-place approval wait.

This module is that explicit exposure surface. It reads the binding from
``ProcessorUnit.allowed_tools`` only (the hard-bound owner; ``config.tools`` and
``config.allowed_tools`` are Claude Code tool names for a harness and must never
grant KAIT tool authority), wraps each bound UTCP tool as an SDK MCP tool, and
runs the call through the shared ``RuntimeToolGate``.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .tool_exposure import (
    as_event as _as_event,
    exposed_tool_names,
    input_schema_for,
    outcome_text as _result_text,
    resolve_manuals,
    run_gated_call,
)

logger = logging.getLogger(__name__)

MCP_SERVER_NAME = "kait"
MCP_TOOL_PREFIX = f"mcp__{MCP_SERVER_NAME}__"


def mcp_tool_name(tool_name: str) -> str:
    """Claude Code's name for a bridged tool (``mcp__<server>__<tool>``)."""
    return f"{MCP_TOOL_PREFIX}{tool_name}"


def is_bridged_tool_name(name: str | None) -> bool:
    return bool(name) and str(name).startswith(MCP_TOOL_PREFIX)


class HarnessMcpBridge:
    """One processor execution's KAIT tool exposure over an in-process MCP server."""

    def __init__(
        self,
        *,
        processor: Any,
        processor_config: Mapping[str, Any],
        context: Mapping[str, Any],
        step: Any,
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        gate_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.processor = processor
        self.processor_config = dict(processor_config or {})
        self.context = context
        self.step = int(step or 1)
        self._emit = emit
        self._gate_factory = gate_factory
        self._gate: Any | None = None
        self.manuals = resolve_manuals(exposed_tool_names(processor)) if processor is not None else {}
        self._servers: dict[str, Any] | None = None

    # -- exposure ---------------------------------------------------------

    @property
    def exposed(self) -> list[str]:
        return list(self.manuals)

    def claude_tool_names(self) -> list[str]:
        """Names to add to the SDK allow-list so Claude Code does not prompt for them.

        Approval for a KAIT tool is KAIT's own gate (HITL). A second Claude Code
        permission prompt would ask the Owner twice for the same call.
        """
        return [mcp_tool_name(name) for name in self.manuals]

    def server_config(self) -> dict[str, Any] | None:
        """``ClaudeAgentOptions.mcp_servers`` entry for the bound tools, or None."""
        if self._servers is None:
            self._servers = self._build_servers()
        return self._servers

    def _build_servers(self) -> dict[str, Any] | None:
        if not self.manuals:
            return None
        from claude_agent_sdk import create_sdk_mcp_server, tool

        sdk_tools = []
        for name, manual in self.manuals.items():
            description = str(manual.get("description") or manual.get("display_name") or name)
            sdk_tools.append(
                tool(name, description, input_schema_for(manual))(self._make_handler(name))
            )
        return {MCP_SERVER_NAME: create_sdk_mcp_server(name=MCP_SERVER_NAME, tools=sdk_tools)}

    def _make_handler(self, tool_name: str):
        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            return await self._run(tool_name, args)

        return handler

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
                    provider="claude_harness",
                )
        return self._gate

    async def _run(self, tool_name: str, args: Mapping[str, Any] | None) -> dict[str, Any]:
        outcome = await run_gated_call(self._runtime_gate(), tool_name, args, self._emit)
        if outcome is None:
            return _text_result("Tool call produced no result", is_error=True)
        text = _result_text(outcome)
        if outcome.kind == "ok":
            return _text_result(text or "ok")
        return _text_result(text or outcome.kind, is_error=True)


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["is_error"] = True
    return result


__all__ = [
    "HarnessMcpBridge",
    "MCP_SERVER_NAME",
    "MCP_TOOL_PREFIX",
    "exposed_tool_names",
    "input_schema_for",
    "is_bridged_tool_name",
    "mcp_tool_name",
    "resolve_manuals",
]
