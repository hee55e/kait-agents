from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.services.governance.audit_writer import write_governance_decision_payload
from kait_os_main.services.governance.evaluator_adapter import build_orchestrator_one_shot_evaluator
from kait_os_main.services.governance.inactive_adapter import (
    _default_assignment_loader,
    _default_context_builder,
    run_inactive_cycle_from_scheduler,
)
from kait_os_main.services.governance.policy_resolver import resolve_single_supervisor_ai_id
from kait_os_main.services.governance.service_runner import run_synthetic_turn_with_service_factory


def build_db_audit_writer(
    *,
    db: Any,
    commit: bool = False,
) -> Callable[[dict[str, Any]], Awaitable[Any]]:
    async def audit_writer(payload: dict[str, Any]) -> Any:
        return await write_governance_decision_payload(db, payload=payload, commit=commit)

    return audit_writer


async def build_process_one_shot_evaluator(
    *,
    db: Any,
    supervisor_ai_instance_id: UUID,
    orchestrator_factory: Callable[[UUID], Awaitable[Any]],
) -> Callable[[dict[str, Any]], Awaitable[Any]]:
    return await build_orchestrator_one_shot_evaluator(
        db=db,
        orchestrator_factory=orchestrator_factory,
        supervisor_ai_instance_id=supervisor_ai_instance_id,
    )


def build_service_synthetic_turn_runner(
    *,
    user: Any,
    session_factory: Callable[[], Any] | None = None,
    service_factory: Callable[..., Any] | None = None,
    enable: bool = False,
) -> Callable[[dict[str, Any]], Awaitable[Any]] | None:
    if not enable:
        return None

    async def runner(effect: dict[str, Any]) -> Any:
        from kait_os_main.schemas.conversation import ConversationTurnRequest

        payload = effect.get("payload") if isinstance(effect, dict) else {}
        if not isinstance(payload, dict):
            raise ValueError("inject_turn effect payload must be an object")
        request = ConversationTurnRequest(
            ai_instance_id=UUID(str(payload["ai_instance_id"])),
            session_id=UUID(str(payload["session_id"])),
            user_message=payload["user_message"],
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        )
        kwargs: dict[str, Any] = {
            "user": user,
            "request": request,
            "interrupt_mode": "save",
        }
        if session_factory is not None:
            kwargs["session_factory"] = session_factory
        if service_factory is not None:
            kwargs["service_factory"] = service_factory
        return await run_synthetic_turn_with_service_factory(**kwargs)

    return runner


async def build_terminal_scheduler_opt_in_bundle(
    *,
    user: Any,
    db: Any,
    enable_audit: bool = False,
    commit_audit: bool = False,
    enable_evaluator: bool = False,
    enable_synthetic_runner: bool = False,
    session_factory: Callable[[], Any] | None = None,
    service_factory: Callable[..., Any] | None = None,
    orchestrator_factory: Callable[[UUID], Awaitable[Any]] | None = None,
    assignment_loader: Callable[..., Awaitable[Any]] | None = None,
    context_builder: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> Callable[..., Awaitable[Any]]:
    """Build an opt-in inactive_cycle_runner for terminal_scheduler.

    Defaults keep every side effect disabled. The returned runner can be passed to
    terminal_scheduler but does nothing dangerous unless specific enables are set.
    """

    audit_writer = build_db_audit_writer(db=db, commit=commit_audit) if enable_audit else None

    async def _orchestrator_factory(ai_id: UUID) -> Any:
        if orchestrator_factory is not None:
            return await orchestrator_factory(ai_id)
        return await OrchestratorManager.get_orchestrator(ai_id, user)

    synthetic_runner = build_service_synthetic_turn_runner(
        user=user,
        session_factory=session_factory,
        service_factory=service_factory,
        enable=enable_synthetic_runner,
    )

    async def inactive_cycle_runner(**kwargs):
        local_kwargs = dict(kwargs)
        hook_result = local_kwargs.get("hook_result")
        user_id = local_kwargs.get("user_id")
        assignment_id = None
        metadata = getattr(hook_result, "metadata", None)
        if isinstance(metadata, dict) and metadata.get("assignment_id") not in (None, ""):
            try:
                assignment_id = UUID(str(metadata.get("assignment_id")))
            except Exception:
                assignment_id = None

        loader = assignment_loader or _default_assignment_loader
        assignment = None
        if assignment_id is not None and isinstance(user_id, UUID):
            assignment = await loader(db, user_id=user_id, assignment_id=assignment_id)

        supervisor_ai_id = resolve_single_supervisor_ai_id(assignment) if assignment is not None else None
        evaluator = None
        if enable_evaluator and supervisor_ai_id is not None:
            evaluator = await build_process_one_shot_evaluator(
                db=db,
                supervisor_ai_instance_id=supervisor_ai_id,
                orchestrator_factory=_orchestrator_factory,
            )

        async def _assignment_loader(_db, *, user_id, assignment_id):
            return assignment

        local_kwargs.pop("assignment_loader", None)
        return await run_inactive_cycle_from_scheduler(
            **local_kwargs,
            assignment_loader=_assignment_loader if assignment is not None else _default_assignment_loader,
            context_builder=context_builder or kwargs.get("context_builder") or _default_context_builder,
            evaluator=evaluator,
            audit_writer=audit_writer,
            synthetic_turn_runner=synthetic_runner,
        )

    return inactive_cycle_runner
