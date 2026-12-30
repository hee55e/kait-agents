"""Runtime tool gate shared by non-LLM agent loops (System One, harnesses).

A tool call issued by a harness-owned loop is indistinguishable from an
LLM-issued call once it reaches the gate: the same
``ToolHandler.execute_tool_calls`` (allow-list, Owner authorization, approval
policy, locks, hooks, timeout), the same pre-execution ``tool_call`` event and
tool-barrier journal row, the same parent-owned in-place approval wait
(``execute_hitl_process``) and the same result journaling and Studio events
(``process_tool_execution_events``). Only the loop that decides to call differs.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

from kait_os_main.core.agents.processor_hooks import PROCESSOR_HOOKS_CONTEXT_KEY, build_processor_hooks_payload
from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_HITL_INTERRUPT
from kait_os_main.core.execution.config import DEFAULT_CONFIG
from kait_os_main.core.execution.executor_config_access import (
    get_executor_config_value,
    resolve_executor_authorization_document,
    to_timeout_int,
)
from kait_os_main.core.execution.processor_types.mixins.recursion.hitl import HitlProcessResult
from kait_os_main.core.execution.processor_types.mixins.recursion.hitl_iteration_adapter import (
    build_hitl_terminal_tool_result_event,
)
from kait_os_main.core.execution.processor_types.mixins.recursion.loop_hitl_impl import execute_hitl_process
from kait_os_main.core.execution.processor_types.mixins.recursion.state import RecursionState
from kait_os_main.core.execution.processor_types.mixins.recursion.streaming import build_pre_execution_tool_event
from kait_os_main.core.execution.processor_types.mixins.recursion.tool_execution import (
    _append_tool_barrier_checkpoint_if_possible,
    process_tool_execution_events,
)
from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory
from kait_os_main.schemas.context_keys import PIPELINE_STATE_RUN_CACHE
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)

_DENIED_STATUSES = frozenset({"hitl_rejected", "hitl_timeout"})

OutcomeKind = Literal["ok", "error", "denied"]


@dataclass(frozen=True)
class ToolOutcome:
    kind: OutcomeKind
    text: str = ""
    payload: Any = None


class RuntimeToolGate:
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
        provider: str = "system_one",
    ) -> None:
        from kait_os_main.core.execution.components.tool_handler import ToolHandler
        from kait_os_main.core.execution.processor_types.llm.execution import LLMExecutionFlowMixin

        pipeline_state = context.get("pipeline_state")
        self.pipeline_state: dict[str, Any] = pipeline_state if isinstance(pipeline_state, dict) else {}
        execution_context = self.pipeline_state.get("_execution_context")
        user = context.get("user")
        self.processor = processor
        self.processor_config = processor_config
        self.processor_name = str(getattr(processor, "name", None) or "Tool loop")
        self.manuals = manuals
        self.step = step
        self.provider = provider
        self.unit_of_work = context.get("unit_of_work")
        self.execution_id = _text(getattr(execution_context, "execution_id", None))
        self.turn_id = LLMExecutionFlowMixin._resolve_stream_turn_identity(self.pipeline_state)
        self.session_id = _text(context.get("session_id"))
        self.user_id = _text(getattr(user, "user_id", None))
        self.ai_instance_id = _text(context.get("ai_instance_id"))
        self.node_id = _text(self.pipeline_state.get("node_id"))
        self.recursion_state = RecursionState(session_id=self.session_id or "", processor_name=self.processor_name)
        self.iteration = 0
        self.messages: list[Any] = []
        self.tool_logs: list[dict[str, Any]] = []

        executor_config = context.get("executor_config")
        if tool_handler is not None:  # test seam; production builds the ordinary gate below
            self.tool_handler = tool_handler
            return
        timeout = to_timeout_int(get_executor_config_value(executor_config, "tool_execution_timeout"))
        self.tool_executor = get_tool_executor_factory().create(
            timeout_seconds=DEFAULT_CONFIG.TOOL_EXECUTION_TIMEOUT if timeout is None else (None if timeout == 0 else timeout),
            db=context.get("db"),
            user=user,
            session_id=context.get("session_id"),
            ai_instance_id=context.get("ai_instance_id"),
            unit_of_work=self.unit_of_work,
            trusted_authorization_document=resolve_executor_authorization_document(executor_config),
        )
        self.tool_handler = ToolHandler(
            self.tool_executor,
            max_tool_result_length=get_executor_config_value(executor_config, "max_tool_result_length"),
            debug_tool_calls=bool(get_executor_config_value(executor_config, "debug_tool_calls")),
        )

    async def call(self, tool_call: dict[str, Any]) -> AsyncIterator[Any]:
        self.iteration += 1
        iteration = self.iteration
        call = {"id": f"som_{uuid4().hex}", "name": tool_call["name"], "args": dict(tool_call.get("args") or {})}
        group_id = f"group_{self.recursion_state.recursion_id}_{iteration}"
        identity = self._identity()
        self._sync_tool_context()

        announced = build_pre_execution_tool_event(
            tool_call=call,
            processor_name=self.processor_name,
            step=self.step,
            recursion_id=self.recursion_state.recursion_id,
            tool_metadata=dict((self.manuals.get(call["name"]) or {}).get("metadata") or {}),
        )
        await _append_tool_barrier_checkpoint_if_possible(
            event_type=announced.get("event"),
            event_data=announced["data"],
            step=self.step,
            iteration=iteration,
            group_id=group_id,
            processor_name=self.processor_name,
            **identity,
        )
        yield safe_json_dumps(announced)

        events = await self.tool_handler.execute_tool_calls(
            [call],
            self.processor,
            self.processor_config,
            self.step,
            iteration,
            True,
            recursion_id=self.recursion_state.recursion_id,
        )
        settled: list[dict[str, Any]] = []
        for event in events:
            if event.get("event") != TOOL_EVENT_HITL_INTERRUPT:
                settled.append(event)
                continue
            result: HitlProcessResult | None = None
            async for item in self._hitl_wait(
                tool_handler=self.tool_handler,
                hitl_event=event,
                tool_calls=[call],
                recursion_state=self.recursion_state,
                session_id_str=identity["session_id"],
                user_id_str=identity["user_id"],
                ai_instance_id_str=identity["ai_instance_id"],
                execution_id_str=identity["execution_id"],
                turn_id_str=identity["turn_id"],
                unit_of_work=self.unit_of_work,
                messages=[],
                processor=self.processor,
                processor_config=self.processor_config,
                step=self.step,
                iteration=iteration,
                streaming_enabled=True,
            ):
                if isinstance(item, HitlProcessResult):
                    result = item
                else:
                    yield item
            if result is None:
                raise RuntimeError("Tool approval wait ended without a settlement result")
            if result.is_terminated:
                settled.append(build_hitl_terminal_tool_result_event(result, SimpleNamespace(tool_calls=[call])))
            else:
                settled.extend(result.new_tool_events or [])

        logged = len(self.tool_logs)
        async for item in process_tool_execution_events(
            settled,
            self.recursion_state,
            self.processor,
            self.step,
            iteration,
            group_id,
            True,
            None,
            self.tool_logs,
            self.messages,
            self.provider,
            original_tool_calls=[call],
            pipeline_state=self.pipeline_state,
            **identity,
        ):
            yield item
        yield self._outcome(call["id"], settled, self.tool_logs[logged:])

    async def _hitl_wait(self, **kwargs: Any) -> AsyncIterator[Any]:
        """Owner approval wait for one interrupted call (overridable per loop)."""
        async for item in execute_hitl_process(**kwargs):
            yield item

    def _outcome(self, call_id: str, settled: list[dict[str, Any]], logs: list[dict[str, Any]]) -> ToolOutcome:
        entry = next((log for log in reversed(logs) if log.get("tool_call_id") == call_id), None)
        if entry is None:
            error = next((event for event in settled if event.get("event") == TOOL_EVENT_ERROR), None)
            message = str(((error or {}).get("data") or {}).get("error") or "tool call produced no result")
            return ToolOutcome("error", text=message)
        text = self._message_text(call_id)
        payload = _as_payload(entry.get("result"))
        if "error" in entry and "result" not in entry:
            return ToolOutcome("error", text=str(entry.get("error") or text), payload=payload)
        if isinstance(payload, Mapping):
            status = str(payload.get("status") or "")
            if status in _DENIED_STATUSES:
                error = payload.get("error")
                message = error.get("message") if isinstance(error, Mapping) else None
                return ToolOutcome("denied", text=str(message or status), payload=payload)
            if payload.get("ok") is False or payload.get("success") is False or payload.get("is_error"):
                error = payload.get("error")
                message = error.get("message") if isinstance(error, Mapping) else error
                return ToolOutcome("error", text=str(message or text or "tool call failed"), payload=payload)
        return ToolOutcome("ok", text=text, payload=payload)

    def _message_text(self, call_id: str) -> str:
        for message in reversed(self.messages):
            if getattr(message, "tool_call_id", None) == call_id:
                content = getattr(message, "content", "")
                return content if isinstance(content, str) else safe_json_dumps(content)
        return ""

    def _identity(self) -> dict[str, str | None]:
        return {
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "user_id": self.user_id,
            "turn_id": self.turn_id,
        }

    def _sync_tool_context(self) -> None:
        """Project runtime identity into the tool context, as the LLM loop does per batch."""
        from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

        updates: dict[str, Any] = {key: value for key, value in self._identity().items() if value and key != "turn_id"}
        if self.node_id:
            updates["node_id"] = self.node_id
        updates[PROCESSOR_HOOKS_CONTEXT_KEY] = build_processor_hooks_payload(
            getattr(self.processor, "processor_id", None), self.processor_config
        )
        run_cache = self.pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if isinstance(run_cache, dict):
            updates[RUN_CACHE_KEY] = run_cache  # the execution-owned object itself, not a copy
        current = get_tool_execution_context()
        changed = {
            key: value
            for key, value in updates.items()
            if not isinstance(current, dict) or key not in current or current[key] != value or (key == RUN_CACHE_KEY and current[key] is not value)
        }
        if changed:
            update_tool_execution_context(changed)


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _as_payload(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


__all__ = ["OutcomeKind", "RuntimeToolGate", "ToolOutcome"]
