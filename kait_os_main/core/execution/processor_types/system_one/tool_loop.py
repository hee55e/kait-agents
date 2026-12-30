"""System One tool loop: observe -> compile one tick -> decide -> execute -> repeat.

The loop is harness-owned control flow (docs.typesafe.ai "How to build": code owns
the control flow; the model appears only where judgment is needed). It never talks
to TypeSafe or the tool gate directly. The processor injects

- ``decide(state, questions) -> answers``: one validated TypeSafe evaluation, and
- a :class:`ToolGate` whose ``call`` streams one tool call through the ordinary
  tool gate: pre-execution events, approval (HITL) waits, result events, and
  finally one :class:`ToolOutcome`.

Gate events are re-yielded as ``{"type": "stream", "event": ...}`` as they arrive,
so Studio sees "calling" and approval cards before a slow tool finishes, exactly as
with the LLM loop. Approval waits happen in place inside the gate, like the LLM
loop; a rejected or timed-out approval stops the loop (``denied``) because a
choice-only decider cannot reason about why the user refused.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.core.execution.processor_configs_parts.contracts.system_one import SystemOneLoopPolicy as LoopPolicy

from ..mixins.recursion.runtime_tool_gate import OutcomeKind, ToolOutcome

from .binding import Decision, Runoff, ToolBinding, compile_tick, decode_tick, judgments

LoopStatus = Literal["running", "done", "stopped"]
StopReason = Literal[
    "done",
    "low_confidence",
    "no_operation",
    "budget",
    "stalled",
    "denied",
    "observation_failed",
    "bootstrap_failed",
    "no_observation",
    "idle_budget",
    "decider_error",
]
_ERROR_LIMIT = 500
_VISIBLE_ERROR_LIMIT = 200


class DecisionUnavailable(RuntimeError):
    """The decider could not produce a usable answer after its own retry policy."""


class ToolGate(Protocol):
    def call(self, tool_call: dict[str, Any]) -> AsyncIterator[Any]:
        """Yield stream events, then exactly one :class:`ToolOutcome`."""
        ...


class StepRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: str
    args: dict[str, Any]
    target: str | None = None
    ok: bool = False
    error: str | None = None
    confidence: float
    progress: float | None = None
    # Consecutive identical idle operations collapse into one record.
    idle: bool = False
    repeat: int = 1


class LoopState(BaseModel):
    """Serializable loop state, returned as the processor's structured result."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1)
    slots: dict[str, list[str]] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    steps: list[StepRecord] = Field(default_factory=list)
    status: LoopStatus = "running"
    stop_reason: StopReason | None = None
    last_decision: dict[str, Any] | None = None
    idle_steps: int = 0
    bootstrapped: list[str] = Field(default_factory=list)


Decide = Callable[[dict[str, Any], dict[str, dict[str, Any]]], Awaitable[Mapping[str, Any]]]


@dataclass
class _Call:
    """One announced gate call; filled while its events are relayed."""

    tool_call: dict[str, Any]
    outcome: ToolOutcome | None = None


async def run_tool_loop(
    state: LoopState,
    *,
    bindings: Sequence[ToolBinding],
    decide: Decide,
    gate: ToolGate,
    policy: LoopPolicy | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Drive the loop, yielding progress events; ``state`` is updated in place."""
    policy = policy or LoopPolicy()
    observers = [binding for binding in bindings if binding.observation is not None]
    if len(observers) != 1:
        yield _stop(state, "no_observation")
        return
    observer = observers[0]
    observation = observer.observation
    assert observation is not None
    while True:
        if sum(1 for step in state.steps if not step.idle) >= policy.max_steps:
            yield _stop(state, "budget")
            return
        call = observation.call(state.context)
        bootstrap = _bootstrap_call(state, observer) if call is None else None
        if bootstrap is not None and observer.bootstrap is not None:
            opened = _Call(bootstrap)
            async for event in _relay(gate, opened):
                yield event
            if opened.outcome is not None and opened.outcome.kind == "ok":
                state.context.update(observer.bootstrap.context_from(opened.outcome.payload))
            call = observation.call(state.context)
        if call is None:
            yield _stop(state, "bootstrap_failed")
            return
        observed = _Call(call)
        async for event in _relay(gate, observed):
            yield event
        if observed.outcome is None or observed.outcome.kind != "ok":
            yield _stop(state, "observation_failed")
            return
        tick = compile_tick(
            bindings,
            goal=state.goal,
            observation=observation.text(observed.outcome.payload, observed.outcome.text),
            slots=state.slots,
            context=state.context,
            recent_steps=[_visible_step(step) for step in state.steps if not step.idle],
        )
        try:
            answers = await decide(tick.state, tick.questions)
            done, progress = judgments(tick, answers)
            if progress is not None and state.steps:
                state.steps[-1].progress = progress
            decision = decode_tick(tick, answers)
            if isinstance(decision, Runoff):
                decision = decision.resolve(await decide(decision.state, decision.questions))
        except DecisionUnavailable as exc:
            state.last_decision = {"operation": None, "error": str(exc)[:_VISIBLE_ERROR_LIMIT]}
            yield _stop(state, "decider_error")
            return
        state.last_decision = {"done": done, **(_describe(decision) or {"operation": None})}
        yield {"type": "system_one_decision", "step": len(state.steps) + 1, "done": done, "decision": _describe(decision)}
        idle = decision is not None and decision.operation.idle
        if done >= policy.done_threshold:
            yield _stop(state, "done")
            return
        if decision is None:
            yield _stop(state, "no_operation")
            return
        if _stalled(state.steps, policy):
            yield _stop(state, "stalled")
            return
        if decision.confidence < policy.confidence_floor:
            yield _stop(state, "low_confidence")
            return
        if idle and state.idle_steps >= policy.max_idle_steps:
            yield _stop(state, "idle_budget")
            return
        step = StepRecord(
            operation=decision.operation.op_id,
            args=dict(decision.tool_call["args"]),
            target=_target(decision),
            confidence=decision.confidence,
            idle=idle,
        )
        acted = _Call(decision.tool_call)
        async for event in _relay(gate, acted):
            yield event
        outcome = acted.outcome
        if outcome is None:
            raise RuntimeError("System One tool gate ended without an outcome")
        finished = _finish(step, outcome)
        if idle:
            state.idle_steps += 1
        previous = state.steps[-1] if state.steps else None
        if idle and previous is not None and previous.idle and previous.operation == finished.operation and previous.ok and finished.ok:
            previous.repeat += 1
            previous.confidence = finished.confidence
        else:
            state.steps.append(finished)
        yield {"type": "system_one_step", "step": state.steps[-1].model_dump()}
        if outcome.kind == "denied":
            yield _stop(state, "denied")
            return


def _bootstrap_call(state: LoopState, observer: ToolBinding) -> dict[str, Any] | None:
    """The one-time call that creates missing context (e.g. opens an isolated session)."""
    spec = observer.bootstrap
    if spec is None or observer.tool in state.bootstrapped:
        return None
    call = spec.call(state.slots)
    if call is not None:
        state.bootstrapped.append(observer.tool)
    return call


async def _relay(gate: ToolGate, call: _Call) -> AsyncIterator[dict[str, Any]]:
    """Stream one gate call, relaying its events as they arrive."""
    async for item in gate.call(dict(call.tool_call)):
        if isinstance(item, ToolOutcome):
            call.outcome = item
        else:
            yield _stream(item)


def _finish(step: StepRecord, outcome: ToolOutcome) -> StepRecord:
    ok = outcome.kind == "ok"
    return step.model_copy(update={"ok": ok, "error": None if ok else (outcome.text or "tool call failed")[:_ERROR_LIMIT]})


def _stalled(steps: Sequence[StepRecord], policy: LoopPolicy) -> bool:
    """Consecutive ineffective acting steps; successful waits are neutral."""
    streak = 0
    for step in reversed(steps):
        if step.idle and step.ok:
            continue
        if step.ok and (step.progress is None or step.progress >= policy.progress_threshold):
            break
        streak += 1
    return streak >= policy.stall_limit


def _target(decision: Decision) -> str | None:
    observed = [arg.name for arg in decision.operation.args if arg.source.kind == "observation"]
    labels = [decision.labels[name] for name in observed if name in decision.labels]
    return ", ".join(labels) or None


def _visible_step(step: StepRecord) -> dict[str, Any]:
    """What the decider sees of an earlier acting step.

    Targets are deliberately omitted: a target label is copied from the page as it
    was *before* the action, so it is stale by construction, and live Jev replays
    (omok, 2026-09-22) showed any "I just acted on X" cue pulling the next choice
    toward waiting even when the current page said it was its turn (wait 0.78 with
    the label, click 0.96 without). Idle steps are excluded for the same reason.
    The current observation is the source of truth; targets stay in the report.
    """
    visible: dict[str, Any] = {"operation": step.operation, "ok": step.ok}
    if step.error:
        visible["error"] = step.error[:_VISIBLE_ERROR_LIMIT]
    return visible


def _describe(decision: Decision | None) -> dict[str, Any] | None:
    if decision is None:
        return None
    return {
        "operation": decision.operation.op_id,
        "args": decision.tool_call["args"],
        "target": _target(decision),
        "confidence": decision.confidence,
        "confidences": decision.confidences,
        "progress": decision.progress,
    }


def _stream(event: Any) -> dict[str, Any]:
    return {"type": "stream", "event": event}


def _stop(state: LoopState, reason: StopReason) -> dict[str, Any]:
    state.status = "done" if reason == "done" else "stopped"
    state.stop_reason = reason
    return {"type": "system_one_stopped", "reason": reason, "state": state.model_dump()}
