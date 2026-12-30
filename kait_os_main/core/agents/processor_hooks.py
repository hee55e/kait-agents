"""Owner hook policy on a ProcessorUnit (``ProcessorUnit.config["hooks"]``).

Same schema and runner as subagent worker hooks (``core/agents/contracts.py``
``normalize_agent_hooks``; ``subagent_worker_hooks.run_worker_tool_hooks``),
but scoped to every tool call the AI's processor makes, including the calls of
its subagent workers. Processor hooks run before worker hooks, so an Owner
PreToolUse veto can never be pre-empted by a worker-declared hook.

The projected payload is server-owned: the recursion runner builds it from the
persisted processor config and projects it into the tool execution context
under ``PROCESSOR_HOOKS_CONTEXT_KEY``; request filter params cannot inject it.
A malformed hook block fails closed: every tool call of the processor is
vetoed with ``processor_hooks_invalid`` until the Owner fixes the config.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.agents.contracts import normalize_agent_hooks
from kait_os_main.core.agents.worker_contract import select_declared_hooks

PROCESSOR_HOOKS_CONFIG_KEY = "hooks"
PROCESSOR_HOOKS_CONTEXT_KEY = "processor_hooks"
PROCESSOR_HOOKS_INVALID_REASON = "processor_hooks_invalid"


@dataclass(frozen=True)
class ProcessorHookSource:
    """Hook source with the attributes the shared hook runner reads."""

    processor_id: str
    hooks: Mapping[str, list[dict[str, Any]]] = field(default_factory=dict)
    invalid_reason: str | None = None
    # Hook occurrence keys are journaled per execution; the prefix keeps them
    # disjoint from worker hook occurrences of the same tool call.
    hook_key_prefix: str = "processor:"
    worker_id: str = ""
    agent_type: str = ""

    def hooks_for(self, event: str, tool_name: str | None = None) -> list[dict[str, Any]]:
        return select_declared_hooks(self.hooks, event, tool_name)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"processor_id": self.processor_id, "hooks": {k: list(v) for k, v in self.hooks.items()}}
        if self.invalid_reason:
            payload["invalid_reason"] = self.invalid_reason
        return payload


def build_processor_hooks_payload(processor_id: Any, processor_config: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Projectable payload for ``processor_config["hooks"]``; ``None`` when no hooks are declared."""

    raw_hooks = (processor_config or {}).get(PROCESSOR_HOOKS_CONFIG_KEY) if isinstance(processor_config, Mapping) else None
    if raw_hooks in (None, {}, []):
        return None
    source_id = str(processor_id or "").strip()
    try:
        hooks = normalize_agent_hooks(raw_hooks)
    except ValueError as exc:
        return ProcessorHookSource(processor_id=source_id, invalid_reason=str(exc)).to_payload()
    if not hooks:
        return None
    return ProcessorHookSource(processor_id=source_id, hooks=hooks).to_payload()


def processor_hook_source_from_context(execution_context: Mapping[str, Any] | None) -> ProcessorHookSource | None:
    if not isinstance(execution_context, Mapping):
        return None
    payload = execution_context.get(PROCESSOR_HOOKS_CONTEXT_KEY)
    if not isinstance(payload, Mapping):
        return None
    hooks = payload.get("hooks")
    return ProcessorHookSource(
        processor_id=str(payload.get("processor_id") or ""),
        hooks=dict(hooks) if isinstance(hooks, Mapping) else {},
        invalid_reason=str(payload.get("invalid_reason") or "") or None,
    )


__all__ = [
    "PROCESSOR_HOOKS_CONFIG_KEY",
    "PROCESSOR_HOOKS_CONTEXT_KEY",
    "PROCESSOR_HOOKS_INVALID_REASON",
    "ProcessorHookSource",
    "build_processor_hooks_payload",
    "processor_hook_source_from_context",
]
