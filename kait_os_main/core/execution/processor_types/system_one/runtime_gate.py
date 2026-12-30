"""System One runtime gate: the shared non-LLM gate with the System One identity.

The gate itself lives in
``processor_types.mixins.recursion.runtime_tool_gate.RuntimeToolGate`` so every
harness-owned loop (System One, Claude harness, later harnesses) reaches the
same ``ToolHandler.execute_tool_calls`` path: allow-list, Owner authorization,
approval policy, locks, hooks, timeout, tool-barrier journal rows and the
parent-owned in-place approval wait. Only the loop that decides to call differs.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from kait_os_main.core.execution.processor_types.mixins.recursion import loop_hitl_impl
from kait_os_main.core.execution.processor_types.mixins.recursion.runtime_tool_gate import (
    OutcomeKind,
    RuntimeToolGate,
    ToolOutcome,
)

# Module-level seam: contract tests patch ``runtime_gate.execute_hitl_process``.
execute_hitl_process = loop_hitl_impl.execute_hitl_process


class SystemOneRuntimeGate(RuntimeToolGate):
    """Streams one tool call at a time through the ordinary gate (``ToolGate``)."""

    def __init__(
        self,
        *,
        processor: Any,
        processor_config: dict[str, Any],
        context: Mapping[str, Any],
        manuals: Mapping[str, Mapping[str, Any]],
        step: int,
        tool_handler: Any | None = None,
    ) -> None:
        super().__init__(
            processor=processor,
            processor_config=processor_config,
            context=context,
            manuals=manuals,
            step=step,
            tool_handler=tool_handler,
            provider="system_one",
        )

    async def _hitl_wait(self, **kwargs: Any) -> AsyncIterator[Any]:
        async for item in execute_hitl_process(**kwargs):
            yield item


__all__ = ["OutcomeKind", "SystemOneRuntimeGate", "ToolOutcome", "execute_hitl_process"]
