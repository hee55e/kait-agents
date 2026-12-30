"""Expiring project credentials for the run endpoints only."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.project import ProjectGraphRun, ProjectRunGrant
from kait_os_main.services.system import project_access as access

TOKEN_PREFIX = 'kait_prun_'
RUN_ROLES = (access.ProjectRole.OWNER, access.ProjectRole.MANAGER)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(db: AsyncSession, *, project_id: UUID, owner_id: UUID, user_id: UUID, hours: int):
    await access._serialize_membership_write(db, project_id)
    if await access.resolve_project_role(db, project_id=project_id, actor_id=owner_id) != access.ProjectRole.OWNER:
        raise access.ProjectAccessDenied()
    if await access.resolve_project_role(db, project_id=project_id, actor_id=user_id) not in RUN_ROLES:
        raise access.ProjectAccessDenied()
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    grant = ProjectRunGrant(project_id=project_id, user_id=user_id, token_digest=digest(token),
                           expires_at=datetime.now(UTC) + timedelta(hours=hours))
    db.add(grant)
    access._audit(db, project_id, owner_id, 'run.grant.issued', user_id)
    await db.flush()
    return grant, token


async def lookup(db: AsyncSession, project_id: UUID, token: str):
    if not token.startswith(TOKEN_PREFIX) or len(token) != len(TOKEN_PREFIX) + 43:
        return None
    return await db.scalar(select(ProjectRunGrant).where(
        ProjectRunGrant.project_id == project_id, ProjectRunGrant.token_digest == digest(token),
        ProjectRunGrant.revoked_at.is_(None), ProjectRunGrant.expires_at > datetime.now(UTC),
    ))


async def active(db: AsyncSession, project_id: UUID, grant_id: UUID, user_id: UUID) -> bool:
    return await db.scalar(select(ProjectRunGrant.grant_id).where(
        ProjectRunGrant.project_id == project_id, ProjectRunGrant.grant_id == grant_id,
        ProjectRunGrant.user_id == user_id, ProjectRunGrant.revoked_at.is_(None),
        ProjectRunGrant.expires_at > datetime.now(UTC),
    )) is not None


async def revoke(db: AsyncSession, *, project_id: UUID, owner_id: UUID, grant_id: UUID):
    await access._serialize_membership_write(db, project_id)
    if await access.resolve_project_role(db, project_id=project_id, actor_id=owner_id) != access.ProjectRole.OWNER:
        raise access.ProjectAccessDenied()
    grant = await db.get(ProjectRunGrant, (project_id, grant_id))
    if grant is None:
        raise access.ProjectAccessDenied()
    if grant.revoked_at is not None:
        return
    grant.revoked_at = datetime.now(UTC)
    await db.execute(update(ProjectGraphRun).where(
        ProjectGraphRun.project_id == project_id, ProjectGraphRun.grant_id == grant_id,
        ProjectGraphRun.status == 'queued',
    ).values(status='denied'))
    access._audit(db, project_id, owner_id, 'run.grant.revoked', grant.user_id)
