"""Apply classified recursion runtime-wake signals at a micro-step boundary."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from kait_os_main.core.common.enums import RuntimeTransitionReason

logger = logging.getLogger(f"{__package__}.loop_iteration_executor")


class RuntimeRunner(Protocol):
    execution_id_str: str
    hot_reignite_pending: bool
    messages: list[object]


class RuntimeIterationCycle(Protocol):
    ai_message: object | None
    ai_text: str
    ai_text_parts: list[str]
    tool_calls: list[dict[str, object]]
    tool_events: list[dict[str, object]]
    skip_postprocess: bool
    yield_to_next_step: bool


@dataclass(frozen=True)
class RuntimeWakeApplicationPorts:
    intercept_pending_input_injection: Callable[[RuntimeIterationCycle], AsyncIterator[object]]
    refresh_messages_from_context_builder: Callable[..., Awaitable[bool]]
    append_tool_result_from_journal_signal: Callable[..., Awaitable[bool]]


async def apply_runtime_abort_signal(
    *,
    runner: RuntimeRunner,
    ports: RuntimeWakeApplicationPorts,
    cycle: RuntimeIterationCycle,
    messages_for_llm: list[object],
    signal: dict[str, object],
    list_execution_input_injections: Callable[[str], list[dict[str, object]]],
    pending_input_identity: Callable[[object], str],
) -> AsyncGenerator[object, None]:
    reason = str(signal.get("reason") or "").strip().lower()
    if reason in {
        RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
        "pending_input_appended",
    }:
        target_identity = str(
            signal.get("pending_input_target_identity") or ""
        ).strip()
        apply_limit = max(1, int(signal.get("pending_input_apply_limit", 1) or 1))
        execution_id = str(runner.execution_id_str or "").strip()
        for _ in range(apply_limit):
            pending_head = None
            if target_identity and execution_id:
                pending_queue = list_execution_input_injections(execution_id)
                pending_head = pending_queue[0] if pending_queue else None
            async for event in ports.intercept_pending_input_injection(cycle):
                yield event
            if target_identity and pending_input_identity(pending_head) == target_identity:
                break
        runner.hot_reignite_pending = True
        cycle.ai_message = None
        cycle.ai_text = ""
        cycle.ai_text_parts.clear()
        cycle.tool_calls = []
        cycle.tool_events = []
        cycle.skip_postprocess = True
        cycle.yield_to_next_step = True
        messages_for_llm[:] = list(runner.messages)
        logger.info(
            "[Recursion] Applied input injection and yielded to the next recursion step"
        )
        yield False
        return

    if reason in {
        RuntimeTransitionReason.JOURNAL_APPEND_REIGNITION.value,
        "journal_append",
    }:
        raw_signal_data = signal.get("signal_data")
        signal_data = raw_signal_data if isinstance(raw_signal_data, dict) else {}
        signal_event_type = str(signal.get("journal_event_type") or "").strip().lower()
        if signal_event_type == "perception_update":
            applied = await ports.refresh_messages_from_context_builder(
                signal_data,
                messages_for_llm,
            )
        else:
            applied = await ports.append_tool_result_from_journal_signal(
                signal_data,
                messages_for_llm,
                cycle=cycle,
            )
        if applied:
            runner.hot_reignite_pending = True
            messages_for_llm[:] = list(runner.messages)
            logger.info(
                "[Recursion] Applied journal append and requested re-ignition (%s)",
                signal.get("journal_event_type"),
            )
            yield True
            return

    yield False


__all__ = ["RuntimeWakeApplicationPorts", "apply_runtime_abort_signal"]
