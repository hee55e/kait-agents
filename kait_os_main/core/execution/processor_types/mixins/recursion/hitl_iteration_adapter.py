"""Adapt recursion HITL lifecycle settlements into iteration-cycle state.

This module owns the executor-side adapter between structured/live HITL lifecycle
results and ``IterationCycle`` tool events/finality.  It deliberately does not
own HITL waiting, decision semantics, approved tool execution, event identity
normalization, or durable checkpoint persistence; those remain delegated to
``loop_hitl_impl`` and the existing normalization/durable-barrier SSOTs through
explicit runtime ports.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Protocol

from kait_os_main.core.common.tool_events import TOOL_EVENT_HITL_INTERRUPT, TOOL_EVENT_RESULT
from kait_os_main.core.execution.browser_auth_wait import (
    BrowserAuthVerificationRequired,
    BrowserAuthWait,
    BrowserAuthWaitResume,
)
from kait_os_main.core.execution.park_wait import (
    ParkVerificationRequired,
    ParkWaitResume,
    validate_park_wait,
)
from kait_os_main.core.runtime.ports.execution import (
    consume_browser_auth_receipt,
    consume_park_receipt,
)
from kait_os_main.utils.json_utils import clone_json_value

from .hitl import HitlProcessResult

logger = logging.getLogger(__name__)


class ToolEventOccurrenceCycle(Protocol):
    """Read-only cycle view shared by pre-ACK and ordinary event stamping."""
    @property
    def tool_calls(self) -> Sequence[Mapping[str, object]]: ...
    @property
    def tool_events(self) -> Sequence[dict[str, object]]: ...
    @property
    def group_id(self) -> str: ...


class HitlIterationExecutorPort(Protocol):
    """Stable executor facade consumed by the adapter.

    Calls intentionally go through the historical executor methods so existing
    subclass and monkeypatch seams remain authoritative.
    """

    def _set_terminal_reason(self, reason: str, *, overwrite: bool = True) -> None: ...

    async def _process_tool_events(
        self, cycle: Any, *, require_durable: bool = False,
    ) -> AsyncGenerator[Any, None]: ...

    async def _finalize_iteration(self, cycle: Any) -> AsyncGenerator[Any, None]: ...

    def _build_hitl_pre_wait_messages(self, cycle: Any) -> list[Any]: ...

    def _hitl_event_tool_call_id(self, event: dict[str, Any]) -> str: ...

    def _validate_hitl_closing_events(
        self,
        selected_hitl_event: dict[str, Any],
        closing_events: list[dict[str, Any]],
    ) -> None: ...

    def _replace_hitl_occurrence(
        self,
        settled_events: list[dict[str, Any]],
        selected_hitl_event: dict[str, Any],
        closing_events: list[dict[str, Any]],
    ) -> list[dict[str, Any]]: ...

    async def _checkpoint_question_result_before_claim_acknowledgement(
        self,
        cycle: Any,
        question_event: dict[str, Any],
        tool_events: list[dict[str, Any]],
    ) -> None: ...

    def _build_hitl_terminal_tool_result_event(
        self,
        hitl_result: HitlProcessResult,
        cycle: Any,
    ) -> dict[str, Any]: ...

    def _is_pending_question_interrupt(self, event: dict[str, Any]) -> bool: ...

    def _is_completed_tool_event(self, event: dict[str, Any]) -> bool: ...

    def _build_tool_execution_identity_kwargs(self) -> dict[str, str | None]: ...

    def _stamp_terminal_tool_event_occurrences(self, cycle: ToolEventOccurrenceCycle) -> None: ...


class HitlIterationRunnerPort(Protocol):
    """Runner state and services required by the HITL iteration adapter."""

    structured_hitl_resume: Any
    structured_hitl_resume_consumed: bool
    mixin: Any
    processor: Any
    processor_config: dict[str, Any]
    recursion_state: Any
    step: int
    streaming_enabled: bool
    execution_id_str: str | None
    session_id_str: str | None
    user_id_str: str | None
    ai_instance_id_str: str | None
    turn_id_str: str | None
    unit_of_work: Any
    checkpoint_writer: Any
    messages: list[Any]
    final_output: str


@dataclass(frozen=True)
class HitlIterationRuntimePorts:
    """Runtime seams kept explicit so historical monkeypatches remain effective."""

    get_bound_execution_process_identity: Callable[[], Any]
    fence_structured_recursion_hitl_resume_side_effect: Callable[..., Any]
    execute_approved_hitl: Callable[..., AsyncGenerator[Any, None]]
    append_tool_barrier_checkpoint_if_possible: Callable[..., Any]
    build_id_normalization_context: Callable[[list[dict[str, Any]]], Any]
    normalize_tool_event_identity: Callable[[dict[str, Any], Any], tuple[str, str]]


def hitl_event_tool_call_id(event: dict[str, Any]) -> str:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    return str(
        data.get("tool_call_id") or data.get("tool_use_id") or data.get("id") or ""
    ).strip()


def replace_hitl_occurrence(
    settled_events: list[dict[str, Any]],
    selected_hitl_event: dict[str, Any],
    closing_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    for index, event in enumerate(settled_events):
        if event is selected_hitl_event:
            return [*settled_events[:index], *closing_events, *settled_events[index + 1 :]]
    raise RuntimeError("selected HITL occurrence disappeared before settlement")


def build_hitl_terminal_tool_result_event(
    hitl_result: HitlProcessResult,
    cycle: Any,
) -> dict[str, Any]:
    reason = str(hitl_result.termination_reason or "hitl_rejected").strip() or "hitl_rejected"
    tool_call = next(
        (
            item
            for item in cycle.tool_calls
            if isinstance(item, dict)
            and str(item.get("id") or item.get("tool_call_id") or "").strip()
            == str(hitl_result.tool_call_id or "").strip()
        ),
        cycle.tool_calls[0] if cycle.tool_calls else {},
    )
    tool_call_id = (
        str(hitl_result.tool_call_id or "").strip()
        or str(tool_call.get("id") or tool_call.get("tool_call_id") or "").strip()
        or None
    )
    tool_name = (
        str(hitl_result.tool_name or "").strip()
        or str(tool_call.get("name") or tool_call.get("tool_name") or "unknown").strip()
        or "unknown"
    )
    message = str(hitl_result.message or "").strip() or (
        "The user rejected the pending tool action. It was not executed. "
        "Do not retry it unless the user explicitly asks again."
    )
    result_payload = {
        "success": False,
        "ok": False,
        "status": reason,
        "error": {
            "code": reason,
            "message": message,
            "retryable": False,
        },
        "user_decision": "rejected" if reason == "hitl_rejected" else "timed_out",
        "tool_name": tool_name,
        "tool_call_id": tool_call_id,
        "tool_executed": False,
        "retry_same_action": False,
    }
    return {
        "event": TOOL_EVENT_RESULT,
        "data": {
            "tool_name": tool_name,
            "tool_call_id": tool_call_id,
            "tool_args": tool_call.get("args") or tool_call.get("tool_args") or {},
            "result": result_payload,
            "status": reason,
            "interrupted": True,
            "interrupted_reason": reason,
            "is_error": False,
            # The tool action is terminal, but the model loop must continue so
            # the user receives a post-decision assistant response.
            "break_recursion": False,
        },
    }


class HitlIterationAdapter:
    """Coordinate HITL lifecycle results into one iteration's settlement surface."""

    def __init__(
        self,
        *,
        executor: HitlIterationExecutorPort,
        runner: HitlIterationRunnerPort,
        runtime_ports: HitlIterationRuntimePorts,
    ) -> None:
        self.executor = executor
        self.runner = runner
        self.runtime_ports = runtime_ports

    async def consume_structured_hitl_resume(
        self,
        cycle: Any,
    ) -> AsyncGenerator[Any, None]:
        verified = getattr(self.runner, "structured_hitl_resume", None)
        if verified is None or bool(getattr(self.runner, "structured_hitl_resume_consumed", False)):
            return
        if isinstance(verified, BrowserAuthWaitResume):
            async for event in self._settle_browser_auth_wait(cycle, verified):
                yield event
            return
        if isinstance(verified, ParkWaitResume):
            async for event in self._settle_park_wait(cycle, verified):
                yield event
            return
        payload = getattr(verified, "structured_resume", None)
        if not isinstance(payload, Mapping):
            raise RuntimeError("verified structured recursion HITL resume payload is invalid")
        pending_tool = payload.get("pending_tool_call")
        if not isinstance(pending_tool, Mapping):
            raise RuntimeError("structured recursion HITL resume pending_tool_call is invalid")
        tool_name = str(pending_tool.get("tool_name") or "").strip()
        tool_call_id = str(pending_tool.get("tool_call_id") or "").strip()
        tool_args = pending_tool.get("tool_args")
        if not tool_name or not tool_call_id or not isinstance(tool_args, Mapping):
            raise RuntimeError("structured recursion HITL resume tool occurrence is invalid")

        decision_kind = str(payload.get("decision_kind") or "").strip()
        if decision_kind not in {
            "question_answered",
            "question_dismissed",
            "approve",
            "modify",
            "reject",
        }:
            raise RuntimeError(
                f"unsupported structured recursion HITL decision kind: {decision_kind or '<missing>'}"
            )
        modified_args = payload.get("modified_args")
        if decision_kind == "modify" and not isinstance(modified_args, Mapping):
            raise RuntimeError("structured recursion HITL modified args are invalid")
        if decision_kind != "modify" and modified_args is not None:
            raise RuntimeError("structured recursion HITL modified args are unexpected")
        ask_resolution = payload.get("ask_resolution")
        if decision_kind.startswith("question_") and not isinstance(ask_resolution, Mapping):
            raise RuntimeError("structured recursion HITL ASK resolution is invalid")
        if not decision_kind.startswith("question_") and ask_resolution is not None:
            raise RuntimeError("structured recursion HITL ASK resolution is unexpected")

        # A fresh successor has a new run cache. Restore restrictions from the
        # validated checkpoint before any stop, modified action or approval replay.
        evidence = getattr(verified, 'evidence', None)
        if evidence is not None:
            from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
            from kait_os_main.core.execution.external_input_boundary import (
                EXTERNAL_INPUT_SEEN_KEY,
                mark_external_input_seen,
            )
            from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

            if evidence.checkpoint_payload.get(EXTERNAL_INPUT_SEEN_KEY) is not False or pending_tool.get('generation_notice'):
                cache = get_tool_execution_context().get(RUN_CACHE_KEY)
                if not isinstance(cache, dict):
                    cache = {}
                    update_tool_execution_context({RUN_CACHE_KEY: cache})
                mark_external_input_seen(cache)
        cycle.tool_calls = [
            {
                "id": tool_call_id,
                "name": tool_name,
                "args": clone_json_value(dict(tool_args)),
            }
        ]
        self.runner.structured_hitl_resume_consumed = True
        context = {
            "tool_name": tool_name,
            "tool_call_id": tool_call_id,
            "tool_args": clone_json_value(dict(tool_args)),
        }
        if decision_kind == 'approve' and pending_tool.get('generation_notice'):
            context['reason'] = pending_tool['generation_notice']

        if decision_kind == "reject":
            self.executor._set_terminal_reason("hitl_rejected")
            hitl_result = HitlProcessResult(
                is_terminated=True,
                termination_reason="hitl_rejected",
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                message=(
                    "The user rejected the pending tool action. It was not executed. "
                    "Do not request or retry the same action again in this turn unless the user explicitly changes that decision."
                ),
            )
            cycle.tool_events = [
                self.executor._build_hitl_terminal_tool_result_event(hitl_result, cycle)
            ]
            cycle.should_continue = True
        else:
            process_identity = self.runtime_ports.get_bound_execution_process_identity()
            if process_identity is None:
                raise RuntimeError(
                    "structured recursion HITL resume lost the server-owned runner identity"
                )
            continuation_execution_id = str(
                getattr(self.runner, "execution_id_str", "") or ""
            ).strip()
            unit_of_work = getattr(self.runner, "unit_of_work", None)
            if not continuation_execution_id or not callable(getattr(unit_of_work, "open", None)):
                raise RuntimeError(
                    "structured recursion HITL resume requires execution identity and unit_of_work"
                )

            async def _side_effect_fence() -> None:
                await self.runtime_ports.fence_structured_recursion_hitl_resume_side_effect(
                    continuation_execution_id=continuation_execution_id,
                    unit_of_work=unit_of_work,
                    process_identity=process_identity,
                )

            decision = SimpleNamespace(
                approved=decision_kind != "question_dismissed",
                modified_args=(
                    clone_json_value(dict(modified_args))
                    if isinstance(modified_args, Mapping)
                    else None
                ),
            )
            hitl_result: HitlProcessResult | None = None
            async for event in self.runtime_ports.execute_approved_hitl(
                tool_handler=self.runner.mixin.tool_handler,
                context=context,
                decision=decision,
                tool_calls=cycle.tool_calls,
                processor=self.runner.processor,
                processor_config=self.runner.processor_config,
                step=self.runner.step,
                iteration=cycle.iteration,
                streaming_enabled=self.runner.streaming_enabled,
                recursion_state=self.runner.recursion_state,
                resume_token=str(payload.get("checkpoint_id") or tool_call_id),
                ask_resolution=(
                    clone_json_value(dict(ask_resolution))
                    if isinstance(ask_resolution, Mapping)
                    else None
                ),
                side_effect_fence=_side_effect_fence,
            ):
                if isinstance(event, HitlProcessResult):
                    hitl_result = event
                else:
                    yield event
            if hitl_result is None or hitl_result.is_terminated:
                raise RuntimeError("structured recursion HITL execution did not settle normally")
            cycle.tool_events = list(hitl_result.new_tool_events or [])
            selected_event = {
                "event": TOOL_EVENT_HITL_INTERRUPT,
                "data": {
                    "tool_name": tool_name,
                    "tool_call_id": tool_call_id,
                    "interrupt_type": "question" if decision_kind.startswith("question_") else "approval",
                },
            }
            if self._approval_question_successor(selected_event, cycle.tool_events) is not None:
                async for event in self.process_hitl_events(cycle):
                    yield event
            else:
                self.executor._validate_hitl_closing_events(selected_event, cycle.tool_events)

        async for event in self.executor._process_tool_events(cycle):
            yield event
        async for event in self.executor._finalize_iteration(cycle):
            yield event
        return

    async def _settle_park_wait(
        self, cycle: Any, resume: ParkWaitResume,
    ) -> AsyncGenerator[Any, None]:
        """Settle any park kind from its committed evidence.

        The kind owns the tool name and the settled result; this path owns only
        the invariant that the restored transcript still ends at exactly one
        unresolved occurrence. Nothing is reconstructed or redispatched from
        producer evidence.
        """
        wait = resume.wait
        kind = validate_park_wait(wait)
        vocab = kind.vocabulary
        messages = self.runner.messages
        tail = messages[-1] if messages else None
        calls = getattr(tail, "tool_calls", None)
        if (
            getattr(tail, "role", None) != "assistant" or not isinstance(calls, list)
            or len(calls) != 1 or not isinstance(calls[0], Mapping)
            or calls[0].get("id") != wait.tool_call_id or calls[0].get("name") != vocab.tool_name
            or not isinstance(calls[0].get("args"), Mapping)
            or cycle.iteration != wait.iteration
            or any(getattr(message, "tool_call_id", None) == wait.tool_call_id for message in messages)
        ):
            raise ParkVerificationRequired("park occurrence is not the unresolved transcript tail")
        settled = kind.settle_result(wait, resume.verdict, resume.evidence)
        await consume_park_receipt(
            resume,
            unit_of_work=self.runner.unit_of_work,
            **self.executor._build_tool_execution_identity_kwargs(),
        )
        cycle.tool_calls = [{"id": wait.tool_call_id, "name": vocab.tool_name, "args": {}}]
        cycle.tool_events = [{"event": TOOL_EVENT_RESULT, "data": settled}]
        async for event in self.executor._process_tool_events(cycle, require_durable=True):
            yield event
        self.runner.structured_hitl_resume_consumed = True
        async for event in self.executor._finalize_iteration(cycle):
            yield event

    async def _settle_browser_auth_wait(
        self, cycle: Any, resume: BrowserAuthWaitResume,
    ) -> AsyncGenerator[Any, None]:
        wait = resume.wait
        if not isinstance(wait, BrowserAuthWait):
            raise BrowserAuthVerificationRequired("invalid browser auth wait")
        wait.journal_binding()
        # The restored transcript must end at this one unresolved call. Never
        # reconstruct or redispatch an operation from producer evidence.
        messages = self.runner.messages
        tail = messages[-1] if messages else None
        calls = getattr(tail, "tool_calls", None)
        if (
            getattr(tail, "role", None) != "assistant" or not isinstance(calls, list)
            or len(calls) != 1 or not isinstance(calls[0], Mapping)
            or calls[0].get("id") != wait.tool_call_id or calls[0].get("name") != "browser"
            or not isinstance(calls[0].get("args"), Mapping)
            or cycle.iteration != wait.iteration
            or any(getattr(message, "tool_call_id", None) == wait.tool_call_id for message in messages)
        ):
            raise BrowserAuthVerificationRequired("browser auth occurrence is not the unresolved transcript tail")
        await consume_browser_auth_receipt(
            resume,
            unit_of_work=self.runner.unit_of_work,
            **self.executor._build_tool_execution_identity_kwargs(),
        )
        cycle.tool_calls = [{"id": wait.tool_call_id, "name": "browser", "args": {}}]
        cycle.tool_events = [{
            "event": TOOL_EVENT_RESULT,
            "data": {
                "tool_name": "browser",
                "tool_call_id": wait.tool_call_id,
                "status": "completed",
                "result": "browser_auth_verified",
            },
        }]
        async for event in self.executor._process_tool_events(cycle, require_durable=True):
            yield event
        self.runner.structured_hitl_resume_consumed = True
        async for event in self.executor._finalize_iteration(cycle):
            yield event

    def build_pre_wait_messages(self, cycle: Any) -> list[Any]:
        """Snapshot the visible assistant/tool-call occurrence before the HITL wait."""
        messages = list(getattr(self.runner, "messages", None) or [])
        current_assistant = cycle.ai_message
        if current_assistant is not None and not any(
            message is current_assistant for message in messages
        ):
            messages.append(current_assistant)
        return messages

    def validate_closing_events(
        self,
        selected_hitl_event: dict[str, Any],
        closing_events: list[dict[str, Any]],
    ) -> None:
        selected_tool_call_id = hitl_event_tool_call_id(selected_hitl_event)
        if not selected_tool_call_id:
            raise RuntimeError("HITL settlement requires selected tool_call_id")
        selected_data = (
            selected_hitl_event.get("data")
            if isinstance(selected_hitl_event.get("data"), dict)
            else {}
        )
        selected_tool_name = str(
            selected_data.get("tool_name") or selected_data.get("name") or ""
        ).strip()
        matching_events: list[dict[str, Any]] = []
        completed_ids: list[str] = []
        for event in closing_events:
            if not isinstance(event, dict) or not self.executor._is_completed_tool_event(event):
                continue
            event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
            event_tool_call_id = hitl_event_tool_call_id(event)
            completed_ids.append(event_tool_call_id)
            event_tool_name = str(
                event_data.get("tool_name") or event_data.get("name") or ""
            ).strip()
            if event_tool_call_id == selected_tool_call_id and event_tool_name in {
                selected_tool_name,
                "unknown",
                "",
            }:
                matching_events.append(event)
        if len(matching_events) != 1:
            raise RuntimeError(
                "HITL settlement requires exactly one closing event for the selected occurrence: "
                f"selected={selected_tool_call_id!r}, completed={completed_ids!r}"
            )

    def _approval_question_successor(
        self,
        selected_event: dict[str, Any],
        events: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """A question is a new wait phase, never an approval's closing result."""
        interrupts = [event for event in events if isinstance(event, dict)
                      and event.get("event") == TOOL_EVENT_HITL_INTERRUPT]
        if not interrupts:
            return None
        selected_data = selected_event.get("data") or {}
        selected_phase = str(selected_data.get("interrupt_type") or "approval").strip().lower()
        selected_name = str(selected_data.get("tool_name") or selected_data.get("name") or "").strip()
        question = interrupts[0]
        question_data = question.get("data") or {}
        if (
            selected_phase != "approval"
            or len(interrupts) != 1
            or not self.executor._is_pending_question_interrupt(question)
            or not hitl_event_tool_call_id(selected_event)
            or hitl_event_tool_call_id(question) != hitl_event_tool_call_id(selected_event)
            or not selected_name
            or str(question_data.get("tool_name") or question_data.get("name") or "").strip() != selected_name
            or any(self.executor._is_completed_tool_event(event) for event in events
                   if isinstance(event, dict))
        ):
            raise RuntimeError("HITL phase handoff requires one exact approval-to-question occurrence without a closing event")
        return question

    async def process_hitl_events(self, cycle: Any) -> AsyncGenerator[Any, None]:
        occurrence_calls = (
            cycle.provider_history_tool_calls
            if isinstance(getattr(cycle, "provider_history_tool_calls", None), list)
            else cycle.tool_calls
        )
        original_occurrences = {
            (
                str(call.get("id") or call.get("tool_call_id") or "").strip(),
                str(call.get("name") or call.get("tool_name") or "").strip(),
            )
            for call in occurrence_calls
            if isinstance(call, Mapping)
        }
        original_hitl_events = []
        for event in cycle.tool_events:
            if event.get("event") != TOOL_EVENT_HITL_INTERRUPT:
                continue
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            occurrence = (
                self.executor._hitl_event_tool_call_id(event),
                str(data.get("tool_name") or data.get("name") or "").strip(),
            )
            if occurrence in original_occurrences:
                original_hitl_events.append(event)
            else:
                logger.warning(
                    "[RecursionMixin] Ignoring unanchored HITL event outside the original tool batch: "
                    "tool_call_id=%s tool_name=%s",
                    occurrence[0],
                    occurrence[1],
                )
        if not original_hitl_events:
            return

        settled_events = list(cycle.tool_events)
        processor = self.runner.processor
        unit_of_work = getattr(self.runner, "unit_of_work", None)
        turn_id = str(getattr(self.runner, "turn_id_str", "") or "").strip()
        if not turn_id:
            raise RuntimeError("recursion HITL wait admission requires explicit runner turn_id")
        if not callable(getattr(unit_of_work, "open", None)):
            raise RuntimeError("recursion HITL wait admission requires explicit runner unit_of_work")

        # Insert at most one question immediately after its approval. A question
        # cannot hand off again, so this remains bounded by twice the original batch.
        for event_index, selected_hitl_event in enumerate(original_hitl_events):
            hitl_result = None
            question_interrupt_pending = self.executor._is_pending_question_interrupt(
                selected_hitl_event
            )
            async for event in self.runner.mixin._execute_hitl_process(
                hitl_event=selected_hitl_event,
                tool_calls=cycle.tool_calls,
                recursion_state=self.runner.recursion_state,
                session_id_str=self.runner.session_id_str,
                user_id_str=self.runner.user_id_str,
                ai_instance_id_str=self.runner.ai_instance_id_str,
                execution_id_str=self.runner.execution_id_str,
                turn_id_str=turn_id,
                unit_of_work=unit_of_work,
                messages=self.executor._build_hitl_pre_wait_messages(cycle),
                processor=processor,
                processor_config=self.runner.processor_config,
                step=self.runner.step,
                iteration=cycle.iteration,
                streaming_enabled=self.runner.streaming_enabled,
                checkpoint_writer=self.runner.checkpoint_writer,
            ):
                if isinstance(event, HitlProcessResult):
                    if question_interrupt_pending:
                        await self.executor._checkpoint_question_result_before_claim_acknowledgement(
                            cycle,
                            selected_hitl_event,
                            event.new_tool_events or [],
                        )
                    hitl_result = event
                else:
                    yield event

            if hitl_result is None:
                raise RuntimeError("HITL lifecycle ended without a settlement result")
            if hitl_result.is_terminated:
                closing_events = [
                    self.executor._build_hitl_terminal_tool_result_event(hitl_result, cycle)
                ]
                self.runner.final_output = ""
                cycle.should_continue = True
            else:
                closing_events = list(hitl_result.new_tool_events or [])
            question_successor = self._approval_question_successor(
                selected_hitl_event, closing_events,
            )
            if question_successor is not None:
                settled_events = self.executor._replace_hitl_occurrence(
                    settled_events, selected_hitl_event, closing_events,
                )
                # Pre-ACK stamping must see the successor at the selected slot,
                # along with all already-settled and still-unresolved siblings.
                cycle.tool_events = settled_events
                original_hitl_events.insert(event_index + 1, question_successor)
                continue
            # ASK's two-pass compatibility seam can intentionally yield no closing
            # event for an explicit dismissal in legacy tests. Approval/tool-action
            # interrupts remain strict because an empty or mismatched result would
            # otherwise fall into generic orphan repair and recreate the approval loop.
            if closing_events or not question_interrupt_pending:
                self.executor._validate_hitl_closing_events(
                    selected_hitl_event,
                    closing_events,
                )
            settled_events = self.executor._replace_hitl_occurrence(
                settled_events,
                selected_hitl_event,
                closing_events,
            )
            cycle.tool_events = settled_events

        cycle.tool_events = settled_events

    async def checkpoint_question_result_before_claim_acknowledgement(
        self,
        cycle: Any,
        question_event: dict[str, Any],
        tool_events: list[dict[str, Any]],
    ) -> None:
        """Persist the exact ASK result while its delivery claim is still owned."""
        question_data = (
            question_event.get("data")
            if isinstance(question_event.get("data"), dict)
            else {}
        )
        question_tool_call_id = str(
            question_data.get("tool_call_id") or question_data.get("tool_use_id") or ""
        ).strip()
        question_tool_name = str(
            question_data.get("tool_name") or question_data.get("name") or ""
        ).strip()
        if not question_tool_call_id or not question_tool_name:
            raise RuntimeError("ASK result barrier requires the selected question tool identity")

        normalization_context = self.runtime_ports.build_id_normalization_context(cycle.tool_calls)
        matching_event: dict[str, Any] | None = None
        for event in tool_events:
            if not isinstance(event, dict) or not self.executor._is_completed_tool_event(event):
                continue
            event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
            original_tool_call_id = str(
                event_data.get("tool_call_id")
                or event_data.get("tool_use_id")
                or event_data.get("id")
                or ""
            ).strip()
            original_tool_name = str(
                event_data.get("tool_name") or event_data.get("name") or ""
            ).strip()
            # ASK pre-ack is fail-closed: the generic normalizer may backfill a
            # fully unanchored result from the remaining tool-call batch.
            if not original_tool_call_id and not original_tool_name:
                continue
            normalized_tool_call_id, normalized_tool_name = (
                self.runtime_ports.normalize_tool_event_identity(
                    event_data,
                    normalization_context,
                )
            )
            if event_data.get("tool_call_id_mismatch_rejected"):
                continue
            if (
                normalized_tool_call_id == question_tool_call_id
                and normalized_tool_name in {question_tool_name, "unknown"}
            ):
                matching_event = event
                break

        if matching_event is None:
            raise RuntimeError(
                "ASK result barrier requires a matching completed question event"
            )

        # The pre-ACK append and ordinary integration replay the same journal key.
        # Bind the final occurrence before the first durable write, using the same
        # stamper and settled event ordering as _process_tool_events; otherwise
        # integration adds an index to an already committed immutable payload.
        settled_events = self.executor._replace_hitl_occurrence(
            cycle.tool_events, question_event, tool_events
        )
        self.executor._stamp_terminal_tool_event_occurrences(
            SimpleNamespace(
                tool_calls=cycle.tool_calls,
                tool_events=settled_events,
                group_id=cycle.group_id,
            )
        )
        semantic_work_observation = self.executor._tool_barrier_semantic_work_observation(
            cycle, settled_events=settled_events,
        )

        identity_kwargs = self.executor._build_tool_execution_identity_kwargs()
        processor_name = str(getattr(self.runner.processor, "name", "") or "")
        matching_event_data = (
            matching_event.get("data")
            if isinstance(matching_event.get("data"), dict)
            else {}
        )
        await self.runtime_ports.append_tool_barrier_checkpoint_if_possible(
            event_type=matching_event.get("event"),
            event_data=matching_event_data,
            step=self.runner.step,
            iteration=cycle.iteration,
            group_id=cycle.group_id,
            processor_name=processor_name,
            semantic_work_observation=semantic_work_observation,
            require_durable=True,
            **identity_kwargs,
        )
