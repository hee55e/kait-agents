from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.services.governance.runtime_hook import maybe_schedule_post_turn_governance

logger = logging.getLogger(__name__)

GovernanceHook = Callable[..., Awaitable[Any]]
InactiveCycleRunner = Callable[..., Awaitable[Any]]
SessionFactory = Callable[[], Any]
_PENDING_GOVERNANCE_TASKS: set[asyncio.Task[Any]] = set()


def _flag(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def _flag_default_true(name: str) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _default_session_factory() -> Any:
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal()


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def should_schedule_post_turn_governance(
    *,
    persistence_completed: bool,
    is_interrupted: bool,
    world_session_id: UUID | str | None,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    target_ai_instance_id: UUID | str | None,
    request_metadata: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    if not persistence_completed:
        return False, "persistence_not_completed"
    if is_interrupted:
        return False, "interrupted_turn"
    if world_session_id:
        return False, "world_session_not_mvp"
    if not _normalize_text(user_id):
        return False, "missing_user_id"
    if not _normalize_text(session_id):
        return False, "missing_session_id"
    if not _normalize_text(target_ai_instance_id):
        return False, "missing_target_ai_instance_id"
    metadata = request_metadata if isinstance(request_metadata, dict) else {}
    if _normalize_text(metadata.get("source")).lower() == "session_supervision" or isinstance(metadata.get("supervision"), dict):
        return False, "supervision_generated_turn"
    return True, "scheduled"


async def _resolve_default_inactive_cycle_runner(
    *,
    db: Any,
    user_id: UUID,
    session_factory: SessionFactory,
) -> InactiveCycleRunner | None:
    if not _flag_default_true("KAIT_ENABLE_GOVERNANCE_OPT_IN"):
        return None
    if not hasattr(db, "execute"):
        return None
    from kait_os_main.services.governance.production_bundle import build_production_opt_in_bundle

    return await build_production_opt_in_bundle(
        db=db,
        user_id=user_id,
        enable_audit=_flag_default_true("KAIT_ENABLE_GOVERNANCE_AUDIT"),
        commit_audit=False,
        enable_evaluator=_flag_default_true("KAIT_ENABLE_GOVERNANCE_EVALUATOR"),
        enable_synthetic_runner=_flag_default_true("KAIT_ENABLE_GOVERNANCE_SYNTHETIC_TURN"),
        session_factory=session_factory,
    )


async def _run_post_turn_governance_task(
    *,
    session_factory: SessionFactory,
    hook: GovernanceHook,
    user_id: UUID | str,
    session_id: UUID | str,
    target_ai_instance_id: UUID | str,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    request_metadata: dict[str, Any] | None,
    source: str,
    inactive_cycle_runner: InactiveCycleRunner | None = None,
    commit_after_inactive_cycle: bool = False,
) -> Any:
    async with session_factory() as db:
        hook_result = await hook(
            db,
            user_id=UUID(str(user_id)),
            session_id=UUID(str(session_id)),
            target_ai_instance_id=UUID(str(target_ai_instance_id)),
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
            terminal_status="completed",
            source=source,
            request_metadata=request_metadata,
            persistence_completed=True,
        )
        resolved_runner = inactive_cycle_runner
        if resolved_runner is None and bool(getattr(hook_result, "scheduled", False)):
            resolved_runner = await _resolve_default_inactive_cycle_runner(
                db=db,
                user_id=UUID(str(user_id)),
                session_factory=session_factory,
            )
        if resolved_runner is not None and bool(getattr(hook_result, "scheduled", False)):
            try:
                inactive_result = await resolved_runner(
                    db=db,
                    hook_result=hook_result,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    target_ai_instance_id=UUID(str(target_ai_instance_id)),
                    reviewed_turn_id=reviewed_turn_id,
                    reviewed_execution_id=reviewed_execution_id,
                    request_metadata=request_metadata,
                    source=source,
                )
            finally:
                if commit_after_inactive_cycle:
                    commit_fn = getattr(db, "commit", None)
                    if callable(commit_fn):
                        await commit_fn()
            return inactive_result
        return hook_result


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    _PENDING_GOVERNANCE_TASKS.discard(task)
    try:
        task.result()
    except asyncio.CancelledError:
        logger.debug("[GovernanceTerminalScheduler] post-turn governance task cancelled")
    except Exception:
        logger.exception("[GovernanceTerminalScheduler] post-turn governance task failed")


def schedule_post_turn_governance_after_terminal_persistence(
    *,
    persistence_completed: bool,
    is_interrupted: bool,
    world_session_id: UUID | str | None,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    target_ai_instance_id: UUID | str | None,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    request_metadata: dict[str, Any] | None = None,
    source: str = "conversation_terminal_persistence",
    session_factory: SessionFactory | None = None,
    hook: GovernanceHook = maybe_schedule_post_turn_governance,
    inactive_cycle_runner: InactiveCycleRunner | None = None,
    commit_after_inactive_cycle: bool = False,
) -> asyncio.Task[Any] | None:
    should_schedule, reason = should_schedule_post_turn_governance(
        persistence_completed=persistence_completed,
        is_interrupted=is_interrupted,
        world_session_id=world_session_id,
        user_id=user_id,
        session_id=session_id,
        target_ai_instance_id=target_ai_instance_id,
        request_metadata=request_metadata,
    )
    if not should_schedule:
        logger.debug("[GovernanceTerminalScheduler] skip post-turn governance: %s", reason)
        return None

    factory = session_factory or _default_session_factory
    task = asyncio.create_task(
        _run_post_turn_governance_task(
            session_factory=factory,
            hook=hook,
            user_id=user_id,
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
            request_metadata=request_metadata,
            source=source,
            inactive_cycle_runner=inactive_cycle_runner,
            commit_after_inactive_cycle=commit_after_inactive_cycle,
        ),
        name="post_turn_governance_after_terminal_persistence",
    )
    _PENDING_GOVERNANCE_TASKS.add(task)
    task.add_done_callback(_consume_task_result)
    return task


async def wait_for_pending_post_turn_governance_tasks(timeout: float | None = None) -> None:
    if not _PENDING_GOVERNANCE_TASKS:
        return
    tasks = list(_PENDING_GOVERNANCE_TASKS)
    if timeout is None:
        await asyncio.gather(*tasks, return_exceptions=True)
        return
    await asyncio.wait(tasks, timeout=timeout)
