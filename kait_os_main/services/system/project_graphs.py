"""Versioned project graph admission, separate from owner-bound AI drafts."""

import json
import os
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.project import ProjectGraphRevision, ProjectGraphRun, ProjectProviderAttempt
from kait_os_main.schemas.jsonb_validation_models_pipeline import CognitivePipelineSchema
from kait_os_main.services.system import project_access as access, project_grants as grants


class ProjectTextGraph(BaseModel):
    """Deliberately finite input → linear text → output preview graph."""

    model_config = ConfigDict(extra='forbid')
    kind: Literal['text_pipeline']
    prefix: Annotated[str, StringConstraints(max_length=256)] = ''
    suffix: Annotated[str, StringConstraints(max_length=256)] = ''


class ProjectPaidTextGraph(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['paid_text_pipeline']


class ProjectStudioGraph(BaseModel):
    """Native Studio document; save is intentionally separate from execution authority."""

    model_config = ConfigDict(extra='forbid')
    kind: Literal['studio_pipeline']
    pipeline: CognitivePipelineSchema

    @model_validator(mode='after')
    def check_document_bounds(self):
        if len(self.pipeline.nodes) > 100 or len(self.pipeline.edges) > 300:
            raise ValueError('Project Studio graph exceeds node or edge limit')
        body = json.dumps(self.pipeline.model_dump(mode='json'), ensure_ascii=False, allow_nan=False)
        if len(body.encode()) > 131072:
            raise ValueError('Project Studio graph exceeds storage limit')
        return self


class SaveProjectGraph(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: Annotated[int, Field(ge=0, strict=True)]
    graph: Annotated[ProjectTextGraph | ProjectPaidTextGraph | ProjectStudioGraph, Field(discriminator="kind")]


async def _latest(db: AsyncSession, project_id: UUID) -> ProjectGraphRevision | None:
    return await db.scalar(select(ProjectGraphRevision).where(ProjectGraphRevision.project_id == project_id)
                           .order_by(ProjectGraphRevision.revision.desc()).limit(1))


async def read_graph(db: AsyncSession, *, project_id: UUID, actor_id: UUID):
    if await access.resolve_project_role(db, project_id=project_id, actor_id=actor_id) is None:
        raise access.ProjectAccessDenied()
    return await _latest(db, project_id)


async def save_graph(db: AsyncSession, *, project_id: UUID, actor_id: UUID, payload: SaveProjectGraph):
    await access._serialize_membership_write(db, project_id)
    if await access.resolve_project_role(db, project_id=project_id, actor_id=actor_id) not in (
        access.ProjectRole.OWNER, access.ProjectRole.MANAGER,
    ):
        raise access.ProjectAccessDenied()
    if isinstance(payload.graph, ProjectPaidTextGraph) and os.environ.get('KAIT_PROJECT_PAID_RUNS') != '1':
        raise access.ProjectAccessDenied()
    prior = await _latest(db, project_id)
    revision = prior.revision if prior is not None else 0
    if payload.expected_revision != revision:
        raise access.ProjectAccessConflict()
    row = ProjectGraphRevision(project_id=project_id, revision=revision + 1, actor_user_id=actor_id,
                               graph=payload.graph.model_dump(mode="json"))
    db.add(row)
    access._audit(db, project_id, actor_id, 'graph.saved')
    await db.flush()
    return row


class QueueProjectGraph(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: UUID
    revision: Annotated[int, Field(ge=1, strict=True)]
    input_text: Annotated[str, StringConstraints(max_length=4096)]


def project_queue_enabled() -> bool:
    return os.environ.get('KAIT_PROJECT_TEXT_QUEUE', '') == '1'


async def queue_run(db: AsyncSession, *, project_id: UUID, actor_id: UUID, payload: QueueProjectGraph, grant_id: UUID | None = None):
    await access._serialize_membership_write(db, project_id)
    if await access.resolve_project_role(db, project_id=project_id, actor_id=actor_id) not in (
        access.ProjectRole.OWNER, access.ProjectRole.MANAGER,
    ):
        raise access.ProjectAccessDenied()
    if grant_id is not None and not await grants.active(db, project_id, grant_id, actor_id):
        raise access.ProjectAccessDenied()
    existing = await db.get(ProjectGraphRun, (project_id, payload.run_id))
    if existing is not None:
        if existing.actor_user_id != actor_id or existing.grant_id != grant_id:
            raise access.ProjectAccessDenied()
        if (existing.revision, existing.input_text) != (payload.revision, payload.input_text):
            raise access.ProjectAccessConflict()
        return existing
    revision = await db.get(ProjectGraphRevision, (project_id, payload.revision))
    if revision is not None and revision.graph.get('kind') == 'studio_pipeline':
        raise access.ProjectAccessDenied()  # Native Studio documents do not imply execution authority.
    if revision is None or (revision.graph.get('kind') == 'paid_text_pipeline'
                            and os.environ.get('KAIT_PROJECT_PAID_RUNS') != '1'):
        raise access.ProjectAccessDenied()
    queued = await db.scalars(select(ProjectGraphRun.run_id).where(
        ProjectGraphRun.project_id == project_id, ProjectGraphRun.status == 'queued',
    ).limit(16))
    if len(queued.all()) >= 16:
        raise access.ProjectAccessConflict()
    row = ProjectGraphRun(project_id=project_id, run_id=payload.run_id, revision=payload.revision,
                          actor_user_id=actor_id, input_text=payload.input_text, grant_id=grant_id)
    db.add(row)
    access._audit(db, project_id, actor_id, 'graph.run.queued')
    await db.flush()
    return row


async def read_run(db: AsyncSession, *, project_id: UUID, actor_id: UUID, run_id: UUID):
    role = await access.resolve_project_role(db, project_id=project_id, actor_id=actor_id)
    if role not in (access.ProjectRole.OWNER, access.ProjectRole.MANAGER):
        raise access.ProjectAccessDenied()
    row = await db.get(ProjectGraphRun, (project_id, run_id))
    if row is None or (role != access.ProjectRole.OWNER and row.actor_user_id != actor_id):
        raise access.ProjectAccessDenied()
    return row


async def process_queued_run(db: AsyncSession, *, project_id: UUID, run_id: UUID) -> None:
    from pydantic import ValidationError

    # Share the same transaction lock with revoke/demotion. This executor is
    # pure and bounded: admission, execution and publication are atomic.
    await access._serialize_membership_write(db, project_id)
    row = await db.get(ProjectGraphRun, (project_id, run_id))
    if row is None or row.status != 'queued':
        return
    role = await access.resolve_project_role(db, project_id=project_id, actor_id=row.actor_user_id)
    if role not in grants.RUN_ROLES or (row.grant_id is not None and not await grants.active(
        db, project_id, row.grant_id, row.actor_user_id,
    )):
        row.status = 'denied'
    else:
        revision = await db.get(ProjectGraphRevision, (project_id, row.revision))
        try:
            graph = ProjectTextGraph.model_validate(revision.graph if revision is not None else None)
        except ValidationError:
            row.status = 'invalid'
        else:
            row.output_text = graph.prefix + row.input_text + graph.suffix
            row.status = 'succeeded'
    access._audit(db, project_id, row.actor_user_id, f'graph.run.{row.status}')


async def drain_project_text_queue(_ctx: dict) -> None:
    if not project_queue_enabled():
        return
    from kait_os_main.db_models.database import AsyncSessionLocal

    from kait_os_main.services.system.project_openai import ProjectProviderError, resolve_openai_call
    from kait_os_main.services.system.project_spend import (
        _finish_attempt, invoke_project_provider_once, recover_ambiguous_attempts,
    )

    await recover_ambiguous_attempts(AsyncSessionLocal)

    async with AsyncSessionLocal() as db:
        batch = (await db.execute(select(ProjectGraphRun.project_id, ProjectGraphRun.run_id, ProjectGraphRevision.graph)
            .join(ProjectGraphRevision, (ProjectGraphRevision.project_id == ProjectGraphRun.project_id)
                  & (ProjectGraphRevision.revision == ProjectGraphRun.revision))
            .where(ProjectGraphRun.status == 'queued', ~select(ProjectProviderAttempt.run_id).where(
                ProjectProviderAttempt.project_id == ProjectGraphRun.project_id,
                ProjectProviderAttempt.run_id == ProjectGraphRun.run_id,
            ).exists())
            .order_by(ProjectGraphRun.created_at, ProjectGraphRun.run_id).limit(32))).all()
    for project_id, run_id, graph in batch:
        if graph.get('kind') == 'paid_text_pipeline':
            try:
                await invoke_project_provider_once(AsyncSessionLocal, project_id=project_id, run_id=run_id,
                                                   resolve_call=resolve_openai_call)
            except access.ProjectAccessConflict:
                continue  # A claimed attempt must never be sent again.
            except access.ProjectAccessDenied:
                await _finish_attempt(AsyncSessionLocal, project_id=project_id, run_id=run_id, output=None)
            except ProjectProviderError:
                continue  # Transport path has already recorded terminal failure.
            continue
        async with AsyncSessionLocal() as db, db.begin():
            try:
                await process_queued_run(db, project_id=project_id, run_id=run_id)
            except access.ProjectAccessDenied:
                continue  # Project deletion cascades to its runs.
