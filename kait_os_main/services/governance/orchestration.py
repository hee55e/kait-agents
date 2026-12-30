from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.services.governance.contracts import ACTION_INJECT, ACTION_NOOP
from kait_os_main.services.governance.effect_dispatcher import build_supervisor_inject_turn_effect
from kait_os_main.services.governance.loop_guard import evaluate_decision_loop_guard
from kait_os_main.services.governance.modes.supervisor.runner import SupervisorEvaluator, run_supervisor_decision

ContextBuilder = Callable[[], Awaitable[dict[str, Any]]]
DecisionAuditWriter = Callable[[dict[str, Any]], Awaitable[Any]]
SyntheticTurnRunner = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class InactiveGovernanceCycleResult:
    action: str
    decision_payload: dict[str, Any]
    effect_envelope: dict[str, Any] | None = None
    runner_result: Any | None = None
    skipped_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


async def run_inactive_supervisor_cycle(
    *,
    assignment_id: UUID,
    session_id: UUID,
    target_ai_id: UUID,
    supervisor_ai_id: UUID,
    context_builder: ContextBuilder,
    evaluator: SupervisorEvaluator,
    decision_config: dict[str, Any] | None = None,
    guard_config: dict[str, Any] | None = None,
    recent_decisions: list[Any] | None = None,
    audit_writer: DecisionAuditWriter | None = None,
    synthetic_turn_runner: SyntheticTurnRunner | None = None,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    decision_id: UUID | None = None,
) -> InactiveGovernanceCycleResult:
    """Run one inactive Supervisor Governance cycle through injected seams.

    This function intentionally has no terminal hook attachment and no global
    service lookup. It is the composition proof before active runtime wiring.
    """

    resolved_decision_id = decision_id or uuid4()
    context = await context_builder()
    parsed = await run_supervisor_decision(
        context=context,
        evaluator=evaluator,
        decision_config=decision_config,
    )
    cycle_index = len(recent_decisions or []) + 1
    guard = evaluate_decision_loop_guard(
        recent_decisions=list(recent_decisions or []),
        guard_config=guard_config,
        next_action=parsed.action,
        next_message=parsed.message,
    )
    if not guard.allowed:
        decision_payload = {
            "decision_id": str(resolved_decision_id),
            "assignment_id": str(assignment_id),
            "session_id": str(session_id),
            "target_ai_instance_id": str(target_ai_id),
            "mode_ai_instance_id": str(supervisor_ai_id),
            "action": ACTION_NOOP,
            "cycle_index": cycle_index,
            "status": "skipped",
            "reason": guard.reason,
            "raw_output": parsed.raw_output,
            "error_info": parsed.error_info,
            "metadata": {**dict(parsed.metadata or {}), **dict(guard.metadata or {})},
        }
        if audit_writer is not None:
            await audit_writer(decision_payload)
        return InactiveGovernanceCycleResult(
            action=ACTION_NOOP,
            decision_payload=decision_payload,
            skipped_reason=guard.reason,
            metadata=guard.metadata,
        )

    decision_payload = {
        "decision_id": str(resolved_decision_id),
        "assignment_id": str(assignment_id),
        "session_id": str(session_id),
        "target_ai_instance_id": str(target_ai_id),
        "mode_ai_instance_id": str(supervisor_ai_id),
        "action": parsed.action,
        "confidence": parsed.confidence,
        "reason": parsed.reason,
        "message_payload": parsed.message,
        "cycle_index": cycle_index,
        "status": "decided",
        "raw_output": parsed.raw_output,
        "error_info": parsed.error_info,
        "metadata": parsed.metadata,
    }

    if parsed.action != ACTION_INJECT:
        if audit_writer is not None:
            await audit_writer(decision_payload)
        return InactiveGovernanceCycleResult(action=ACTION_NOOP, decision_payload=decision_payload)

    effect_envelope = build_supervisor_inject_turn_effect(
        policy_id=assignment_id,
        decision_id=resolved_decision_id,
        session_id=session_id,
        supervisor_ai_id=supervisor_ai_id,
        target_ai_id=target_ai_id,
        cycle_index=cycle_index,
        message=parsed.message,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
    )
    runner_result = None
    if synthetic_turn_runner is not None:
        try:
            runner_result = await synthetic_turn_runner(effect_envelope)
            decision_payload["status"] = "applied"
        except Exception as exc:
            decision_payload["status"] = "failed"
            decision_payload["error_info"] = {
                "error": "synthetic_turn_runner_failed",
                "message": str(exc),
            }
            if audit_writer is not None:
                await audit_writer(decision_payload)
            raise
    if audit_writer is not None:
        await audit_writer(decision_payload)
    return InactiveGovernanceCycleResult(
        action=ACTION_INJECT,
        decision_payload=decision_payload,
        effect_envelope=effect_envelope,
        runner_result=runner_result,
    )
