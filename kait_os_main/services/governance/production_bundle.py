from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.db_models.user import User
from kait_os_main.services.governance.inactive_adapter import _default_context_builder, run_inactive_cycle_from_scheduler
from kait_os_main.services.governance.wiring import (
    build_db_audit_writer,
    build_process_one_shot_evaluator,
    build_service_synthetic_turn_runner,
)
from kait_os_main.services.governance.inactive_adapter import _default_assignment_loader
from kait_os_main.services.governance.policy_resolver import resolve_single_supervisor_ai_id

UserLoader = Callable[..., Awaitable[Any | None]]
AssignmentLoader = Callable[..., Awaitable[Any | None]]
ContextBuilderFactory = Callable[..., Awaitable[dict[str, Any]]]


async def _default_user_loader(db, *, user_id: UUID) -> User | None:
    result = await db.execute(select(User).where(User.user_id == user_id))
    return result.scalar_one_or_none()


async def build_production_opt_in_bundle(
    *,
    db: Any,
    user_id: UUID,
    enable_audit: bool = False,
    commit_audit: bool = False,
    enable_evaluator: bool = False,
    enable_synthetic_runner: bool = False,
    user_loader: UserLoader = _default_user_loader,
    assignment_loader: AssignmentLoader = _default_assignment_loader,
    context_builder: ContextBuilderFactory | None = None,
    session_factory: Callable[[], Any] | None = None,
    service_factory: Callable[..., Any] | None = None,
    orchestrator_factory: Callable[[UUID], Awaitable[Any]] | None = None,
) -> Callable[..., Awaitable[Any]]:
    """Build production opt-in inactive_cycle_runner for terminal scheduler.

    All side effects remain explicitly gated. If evaluator or user resolution is
    unavailable, the returned runner degrades to the same safe skip semantics as
    inactive_adapter.
    """

    loaded_user = await user_loader(db, user_id=user_id)
    audit_writer = build_db_audit_writer(db=db, commit=commit_audit) if enable_audit else None
    synthetic_runner = build_service_synthetic_turn_runner(
        user=loaded_user,
        session_factory=session_factory,
        service_factory=service_factory,
        enable=enable_synthetic_runner and loaded_user is not None,
    )

    async def _orchestrator_factory(ai_id: UUID) -> Any:
        if orchestrator_factory is not None:
            return await orchestrator_factory(ai_id)
        from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager

        if loaded_user is None:
            raise ValueError("Cannot build production evaluator without resolved user")
        return await OrchestratorManager.get_orchestrator(ai_id, loaded_user)

    async def inactive_cycle_runner(**kwargs):
        assignment_id = None
        hook_result = kwargs.get("hook_result")
        metadata = getattr(hook_result, "metadata", None)
        if isinstance(metadata, dict) and metadata.get("assignment_id") not in (None, ""):
            try:
                assignment_id = UUID(str(metadata.get("assignment_id")))
            except Exception:
                assignment_id = None

        assignment = None
        if assignment_id is not None:
            assignment = await assignment_loader(db, user_id=user_id, assignment_id=assignment_id)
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

        local_kwargs = dict(kwargs)
        local_kwargs.pop("assignment_loader", None)
        return await run_inactive_cycle_from_scheduler(
            **local_kwargs,
            assignment_loader=_assignment_loader if assignment is not None else assignment_loader,
            context_builder=context_builder or kwargs.get("context_builder") or _default_context_builder,
            evaluator=evaluator,
            audit_writer=audit_writer,
            synthetic_turn_runner=synthetic_runner,
        )

    return inactive_cycle_runner
