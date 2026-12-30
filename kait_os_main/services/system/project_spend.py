"""Fail-closed admission for a single bounded provider attempt.

The limit charges the full verified upper bound; ambiguous transport starts
are never refunded or retried. This module does not resolve personal keys.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Awaitable, Callable
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kait_os_main.db_models.project import ProjectGraphRevision, ProjectGraphRun, ProjectProviderAttempt, ProjectSpendBudget
from kait_os_main.services.system import project_access as access, project_grants as grants


@dataclass(frozen=True, slots=True)
class BoundedProjectCall:
    project_id: UUID
    max_cost_microusd: int
    invoke: Callable[[str], Awaitable[str]] = field(repr=False)


async def invoke_project_provider_once(
    sessions: async_sessionmaker[AsyncSession],
    *, project_id: UUID, run_id: UUID,
    resolve_call: Callable[[UUID, dict, str], BoundedProjectCall | None],
) -> str:
    """Persist authorization, hard charge, and one-shot claim before transport.

    The trusted server resolver must return an adapter bound to a project-only
    credential, verified price and bounded request. None means unavailable.
    No route or generic graph can install its own resolver.
    """
    async with sessions.begin() as db:
        await access._serialize_membership_write(db, project_id)
        run = await db.get(ProjectGraphRun, (project_id, run_id))
        if run is None or run.status != 'queued':
            raise access.ProjectAccessDenied()
        if await access.resolve_project_role(db, project_id=project_id, actor_id=run.actor_user_id) not in grants.RUN_ROLES:
            raise access.ProjectAccessDenied()
        if run.grant_id is not None and not await grants.active(db, project_id, run.grant_id, run.actor_user_id):
            raise access.ProjectAccessDenied()
        if await db.get(ProjectProviderAttempt, (project_id, run_id)) is not None:
            raise access.ProjectAccessConflict()
        revision = await db.get(ProjectGraphRevision, (project_id, run.revision))
        if revision is None or revision.graph.get('kind') != 'paid_text_pipeline':
            raise access.ProjectAccessDenied()
        input_text = run.input_text
        call = resolve_call(project_id, revision.graph, input_text)
        if (call is None or call.project_id != project_id or type(call.max_cost_microusd) is not int
                or not 0 < call.max_cost_microusd < 10**12):
            raise access.ProjectAccessDenied()
        charged = await db.scalar(update(ProjectSpendBudget).where(
            ProjectSpendBudget.project_id == project_id,
            ProjectSpendBudget.enabled.is_(True),
            ProjectSpendBudget.hard_limit_microusd - ProjectSpendBudget.committed_microusd >= call.max_cost_microusd,
        ).values(committed_microusd=ProjectSpendBudget.committed_microusd + call.max_cost_microusd)
          .returning(ProjectSpendBudget.project_id))
        if charged is None:
            raise access.ProjectAccessDenied()
        db.add(ProjectProviderAttempt(project_id=project_id, run_id=run_id, reserved_microusd=call.max_cost_microusd))
        access._audit(db, project_id, run.actor_user_id, 'graph.provider.claimed')
    # A committed attempt is never sent again, even if the result write fails.
    try:
        output = await call.invoke(input_text)
        if not isinstance(output, str) or len(output) > 16384:
            raise ValueError('Invalid bounded provider response')
    except Exception:
        await _finish_attempt(sessions, project_id=project_id, run_id=run_id, output=None)
        raise
    if not await _finish_attempt(sessions, project_id=project_id, run_id=run_id, output=output):
        raise access.ProjectAccessDenied()
    return output


async def _finish_attempt(
    sessions: async_sessionmaker[AsyncSession], *, project_id: UUID, run_id: UUID, output: str | None,
) -> bool:
    async with sessions.begin() as db:
        await access._serialize_membership_write(db, project_id)
        run = await db.get(ProjectGraphRun, (project_id, run_id))
        if run is None or run.status != 'queued':
            return False  # Never publish over a concurrent revocation.
        role = await access.resolve_project_role(db, project_id=project_id, actor_id=run.actor_user_id)
        permitted = role in grants.RUN_ROLES and (run.grant_id is None or await grants.active(
            db, project_id, run.grant_id, run.actor_user_id,
        ))
        if not permitted:
            run.status = 'denied'
        elif output is None:
            run.status = 'invalid'
        else:
            run.status = 'succeeded'
            run.output_text = output
        access._audit(db, project_id, run.actor_user_id, f'graph.run.{run.status}')
        published = run.status == 'succeeded'
    return published


async def recover_ambiguous_attempts(sessions: async_sessionmaker[AsyncSession]) -> None:
    """After process loss, terminate stale claims without refund or retry."""
    cutoff = datetime.now(UTC) - timedelta(minutes=2)
    async with sessions() as db:
        rows = (await db.execute(select(ProjectProviderAttempt.project_id, ProjectProviderAttempt.run_id)
            .join(ProjectGraphRun, (ProjectGraphRun.project_id == ProjectProviderAttempt.project_id)
                  & (ProjectGraphRun.run_id == ProjectProviderAttempt.run_id))
            .where(ProjectGraphRun.status == 'queued', ProjectProviderAttempt.started_at < cutoff).limit(32))).all()
    for project_id, run_id in rows:
        await _finish_attempt(sessions, project_id=project_id, run_id=run_id, output=None)
