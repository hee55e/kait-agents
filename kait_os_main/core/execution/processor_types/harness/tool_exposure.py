"""Shared KAIT tool exposure for external harness loops.

A harness owns its own agent loop, so KAIT's context builder and UTCP mirroring do
not run for it. The tools a processor is hard-bound to still have to be reachable
from that loop, and they must stay behind KAIT's own gate: allow-list, Owner
authorization, approval policy, locks, hooks, timeout, tool-barrier journal rows
and the in-place approval wait.

This module owns the parts that do not depend on the harness wire format: the
binding authority (``ProcessorUnit.allowed_tools`` only), UTCP manual resolution,
input-schema projection and the gated call itself. Each harness adapts the result
to its own tool surface (Claude in-process MCP, Codex dynamic tools).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)


def exposed_tool_names(processor: Any) -> list[str]:
    """The processor's hard-bound UTCP tools — ``ProcessorUnit.allowed_tools`` only."""
    from kait_os_main.tools.allowed_tools import resolve_processor_hard_bound_tool_names

    return resolve_processor_hard_bound_tool_names(processor)


def resolve_manuals(tool_names: list[str]) -> dict[str, dict[str, Any]]:
    """Resolve the UTCP manuals for the bound tools; unknown names are skipped."""
    from kait_os_main.tools.tool_registry import get_utcp_manual

    manuals: dict[str, dict[str, Any]] = {}
    for name in tool_names:
        manual = get_utcp_manual(name)
        if isinstance(manual, dict):
            manuals[name] = manual
        else:
            logger.warning("[HarnessToolExposure] Bound tool has no UTCP manual and is not exposed: %s", name)
    return manuals


def input_schema_for(manual: Mapping[str, Any]) -> dict[str, Any]:
    """Project a UTCP manual's input schema into the JSON Schema the harness expects."""
    from kait_os_main.core.llm_direct.utils import sanitize_tool_schema_for_model

    raw = manual.get("inputs") or manual.get("parameters") or {"type": "object", "properties": {}}
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    schema = sanitize_tool_schema_for_model(raw, action_contract=metadata.get("action_contract"))
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return {"type": "object", "properties": {}}
    return schema


def as_event(item: Any) -> dict[str, Any] | None:
    if isinstance(item, dict):
        return item
    if isinstance(item, str):
        try:
            parsed = json.loads(item)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def outcome_text(outcome: Any) -> str:
    from kait_os_main.utils.json_utils import safe_json_dumps

    if outcome.text:
        return outcome.text
    if outcome.payload is not None:
        return safe_json_dumps(outcome.payload)
    return ""


async def run_gated_call(
    gate: Any,
    tool_name: str,
    args: Mapping[str, Any] | None,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
) -> Any | None:
    """Run one harness-issued tool call through the shared gate, emitting its events.

    Returns the gate's ``ToolOutcome`` (or None when the gate produced none).
    """
    from kait_os_main.core.execution.processor_types.mixins.recursion.runtime_tool_gate import ToolOutcome

    outcome: Any | None = None
    async for item in gate.call({"name": tool_name, "args": dict(args or {})}):
        if isinstance(item, ToolOutcome):
            outcome = item
            continue
        event = as_event(item)
        if event is not None:
            await emit(event)
    return outcome


__all__ = [
    "as_event",
    "exposed_tool_names",
    "input_schema_for",
    "outcome_text",
    "resolve_manuals",
    "run_gated_call",
]
