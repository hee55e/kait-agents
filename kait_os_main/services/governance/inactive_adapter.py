from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.crud.governance import crud_governance
from kait_os_main.db_models.governance import GovernanceModeAssignment
from kait_os_main.services.governance.context_builder import build_durable_supervisor_context
from kait_os_main.services.governance.modes.supervisor.runner import SupervisorEvaluator
from kait_os_main.services.governance.orchestration import InactiveGovernanceCycleResult, run_inactive_supervisor_cycle
from kait_os_main.services.governance.loop_guard import has_owner_input_after_reviewed_turn
from kait_os_main.services.governance.policy_resolver import resolve_single_supervisor_ai_id

AssignmentLoader = Callable[..., Awaitable[GovernanceModeAssignment | Any | None]]
ContextBuilderFactory = Callable[..., Awaitable[dict[str, Any]]]
DecisionAuditWriter = Callable[[dict[str, Any]], Awaitable[Any]]
SyntheticTurnRunner = Callable[[dict[str, Any]], Awaitable[Any]]


async def _default_assignment_loader(db, *, user_id: UUID, assignment_id: UUID):
    return await crud_governance.get_assignment(db, user_id=user_id, assignment_id=assignment_id)


async def _default_context_builder(
    db,
    *,
    assignment: Any,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    supervisor_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> dict[str, Any]:
    context_config = assignment.context_config if isinstance(getattr(assignment, "context_config", None), dict) else {}
    history_limit = int(context_config.get("history_message_limit") or 12)
    return await build_durable_supervisor_context(
        db,
        session_id=session_id,
        user_id=user_id,
        target_ai_instance_id=target_ai_instance_id,
        supervisor_ai_instance_id=supervisor_ai_instance_id,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=UUID(str(reviewed_execution_id)) if reviewed_execution_id else None,
        history_limit=history_limit,
    )


def _assignment_id_from_hook_result(hook_result: Any) -> UUID | None:
    metadata = getattr(hook_result, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("assignment_id")
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except Exception:
        return None


def _assignment_config(assignment: Any, field: str) -> dict[str, Any]:
    value = getattr(assignment, field, None)
    return value if isinstance(value, dict) else {}


async def run_inactive_cycle_from_scheduler(
    *,
    db,
    hook_result: Any,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    request_metadata: dict[str, Any] | None = None,
    source: str = "terminal_scheduler",
    assignment_loader: AssignmentLoader = _default_assignment_loader,
    context_builder: ContextBuilderFactory = _default_context_builder,
    evaluator: SupervisorEvaluator | None = None,
    audit_writer: DecisionAuditWriter | None = None,
    synthetic_turn_runner: SyntheticTurnRunner | None = None,
) -> InactiveGovernanceCycleResult | dict[str, Any]:
    """Bridge terminal scheduler hook_result to inactive supervisor orchestration.

    This adapter is opt-in. If no evaluator is provided, it returns a skipped
    result and does not create decisions/effects.
    """

    if not bool(getattr(hook_result, "scheduled", False)):
        return {"status": "skipped", "reason": "hook_not_scheduled"}

    assignment_id = _assignment_id_from_hook_result(hook_result)
    if assignment_id is None:
        return {"status": "skipped", "reason": "missing_assignment_id"}

    assignment = await assignment_loader(db, user_id=user_id, assignment_id=assignment_id)
    if assignment is None:
        return {"status": "skipped", "reason": "assignment_not_found"}

    supervisor_ai_id = resolve_single_supervisor_ai_id(assignment)
    if supervisor_ai_id is None:
        return {"status": "skipped", "reason": "missing_supervisor_ai"}

    if evaluator is None:
        return {"status": "skipped", "reason": "missing_evaluator", "assignment_id": str(assignment_id)}

    context_cache: dict[str, Any] = {}

    async def _context_builder() -> dict[str, Any]:
        if "value" not in context_cache:
            context_cache["value"] = await context_builder(
                db,
                assignment=assignment,
                user_id=user_id,
                session_id=session_id,
                target_ai_instance_id=target_ai_instance_id,
                supervisor_ai_instance_id=supervisor_ai_id,
                reviewed_turn_id=reviewed_turn_id,
                reviewed_execution_id=reviewed_execution_id,
            )
        return context_cache["value"]

    built_context = await _context_builder()
    recent_history = built_context.get("recent_history") if isinstance(built_context, dict) else None
    guard_config = _assignment_config(assignment, "guard_config")
    if bool(guard_config.get("stop_on_owner_input", True)) and isinstance(recent_history, list):
        if has_owner_input_after_reviewed_turn(recent_history, reviewed_turn_id=reviewed_turn_id):
            return {
                "status": "skipped",
                "reason": "owner_input_after_reviewed_turn",
                "assignment_id": str(assignment_id),
            }

    recent_decisions = []
    if hasattr(db, "execute"):
        recent_decisions = await crud_governance.list_recent_decisions(
            db,
            user_id=user_id,
            session_id=session_id,
            assignment_id=assignment_id,
            mode_id="supervisor",
            limit=max(10, int(guard_config.get("max_cycles_per_owner_turn", 3)) + 5),
        )

    async def _audit_writer(payload: dict[str, Any]) -> Any:
        if audit_writer is None:
            return None
        enriched = dict(payload)
        enriched.setdefault("user_id", str(user_id))
        enriched.setdefault("trigger_type", "post_turn_completed")
        enriched.setdefault(
            "trigger_ref",
            {
                "reviewed_turn_id": reviewed_turn_id,
                "reviewed_execution_id": str(reviewed_execution_id) if reviewed_execution_id else None,
                "source": source,
            },
        )
        return await audit_writer(enriched)

    return await run_inactive_supervisor_cycle(
        assignment_id=assignment_id,
        session_id=session_id,
        target_ai_id=target_ai_instance_id,
        supervisor_ai_id=supervisor_ai_id,
        context_builder=_context_builder,
        evaluator=evaluator,
        decision_config=_assignment_config(assignment, "decision_config"),
        guard_config=guard_config,
        recent_decisions=recent_decisions,
        audit_writer=_audit_writer if audit_writer is not None else None,
        synthetic_turn_runner=synthetic_turn_runner,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
    )
