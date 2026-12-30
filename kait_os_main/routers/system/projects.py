"""Authenticated Studio project membership surface; not a public proxy allowlist."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Annotated, Literal

from kait_os_main.db_models import Project, ProjectAuditEvent, ProjectInvitation, ProjectMember, User
from kait_os_main.db_models.database import get_db
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.system import project_access as access, project_graphs as graphs, project_grants as grants


def disable_cache(response: Response) -> None:
    response.headers['Cache-Control'] = 'no-store'


router = APIRouter(dependencies=[Depends(disable_cache)])
Actor = Annotated[User, Depends(get_current_active_user)]
Db = Annotated[AsyncSession, Depends(get_db)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    invitee_user_id: UUID
    role: Literal['manager', 'member']


class RoleChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['manager', 'member']

def missing() -> HTTPException:
    return HTTPException(404, 'Project resource not found', headers={'Cache-Control': 'no-store'})


def summary(project: Project, role: access.ProjectRole) -> dict:
    return {'project_id': project.project_id, 'name': project.name, 'role': role}


def invitation_summary(invite: ProjectInvitation, project: Project) -> dict:
    return {'invitation_id': invite.invitation_id, 'project_id': project.project_id,
            'project_name': project.name, 'role': invite.role, 'expires_at': invite.expires_at}


@router.get('')
async def list_projects(request: Request, actor: Actor, db: Db):
    allowed = getattr(request.state, 'preview_projects', None)
    owned = (await db.scalars(select(Project).where(Project.owner_user_id == actor.user_id)
                              .order_by(Project.name, Project.project_id))).all()
    joined = (await db.execute(select(Project, ProjectMember.role).join(
        ProjectMember, and_(ProjectMember.project_id == Project.project_id, ProjectMember.user_id == actor.user_id,
                            ProjectMember.revoked_at.is_(None)))
        .where(Project.owner_user_id != actor.user_id).order_by(Project.name, Project.project_id))).all()
    return [summary(p, role) for p, role in [(p, access.ProjectRole.OWNER) for p in owned] + joined
            if allowed is None or p.project_id in allowed]


@router.post('', status_code=201)
async def create(payload: ProjectCreate, actor: Actor, db: Db):
    project = await access.create_project(db, actor_id=actor.user_id, name=payload.name)
    result = summary(project, access.ProjectRole.OWNER)
    await db.commit()
    return result


@router.get('/invitations')
async def inbox(request: Request, actor: Actor, db: Db):
    allowed = getattr(request.state, 'preview_projects', None)
    rows = (await db.execute(select(ProjectInvitation, Project).join(Project).where(
        ProjectInvitation.invitee_user_id == actor.user_id,
        ProjectInvitation.expires_at > datetime.now(UTC),
        ProjectInvitation.accepted_at.is_(None), ProjectInvitation.cancelled_at.is_(None),
    ).order_by(ProjectInvitation.created_at.desc(), ProjectInvitation.invitation_id))).all()
    return [invitation_summary(invite, project) for invite, project in rows if allowed is None or project.project_id in allowed]


@router.get('/{project_id}')
async def detail(project_id: UUID, actor: Actor, db: Db):
    role = await access.resolve_project_role(db, project_id=project_id, actor_id=actor.user_id)
    if role is None:
        raise missing()
    return summary(await db.get(Project, project_id), role)


@router.get('/{project_id}/access')
async def access_panel(project_id: UUID, actor: Actor, db: Db):
    if await access.resolve_project_role(db, project_id=project_id, actor_id=actor.user_id) != access.ProjectRole.OWNER:
        raise missing()
    members = (await db.execute(select(ProjectMember.user_id, ProjectMember.role, User.username, User.is_active)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project_id, ProjectMember.revoked_at.is_(None))
        .order_by(ProjectMember.user_id))).all()
    invites = (await db.scalars(select(ProjectInvitation).where(
        ProjectInvitation.project_id == project_id, ProjectInvitation.expires_at > datetime.now(UTC),
        ProjectInvitation.accepted_at.is_(None), ProjectInvitation.cancelled_at.is_(None),
    ).order_by(ProjectInvitation.created_at.desc(), ProjectInvitation.invitation_id))).all()
    events = (await db.scalars(select(ProjectAuditEvent).where(ProjectAuditEvent.project_id == project_id)
        .order_by(ProjectAuditEvent.created_at.desc(), ProjectAuditEvent.event_id).limit(50))).all()
    return {
        'members': [dict(user_id=uid, role=role, username=username, account_active=active)
                    for uid, role, username, active in members],
        'invitations': [dict(invitation_id=i.invitation_id, invitee_user_id=i.invitee_user_id,
                             role=i.role, expires_at=i.expires_at) for i in invites],
        'recent_activity': [dict(event_id=e.event_id, actor_user_id=e.actor_user_id,
                                 subject_user_id=e.subject_user_id, action=e.action, created_at=e.created_at)
                            for e in events],
    }


@router.post('/{project_id}/invitations', status_code=201)
async def invite(project_id: UUID, payload: InviteCreate, actor: Actor, db: Db):
    try:
        invitation = await access.invite_member(db, project_id=project_id, actor_id=actor.user_id,
                                                invitee_id=payload.invitee_user_id, role=access.ProjectRole(payload.role))
    except access.ProjectAccessDenied:
        raise missing() from None
    except access.ProjectAccessConflict:
        raise HTTPException(409, 'This account already has project access') from None
    result = invitation_summary(invitation, await db.get(Project, project_id))
    await db.commit()
    return result


@router.post('/{project_id}/invitations/{invitation_id}/accept')
async def accept(project_id: UUID, invitation_id: UUID, actor: Actor, db: Db):
    try:
        role = await access.accept_invitation(db, project_id=project_id, actor_id=actor.user_id,
                                              invitation_id=invitation_id)
    except access.ProjectAccessDenied:
        raise missing() from None
    result = summary(await db.get(Project, project_id), role)
    await db.commit()
    return result


@router.patch('/{project_id}/members/{member_id}', status_code=204)
async def change_role(project_id: UUID, member_id: UUID, payload: RoleChange, actor: Actor, db: Db):
    try:
        await access.change_member_role(db, project_id=project_id, actor_id=actor.user_id,
                                        member_id=member_id, role=access.ProjectRole(payload.role))
    except access.ProjectAccessDenied:
        raise missing() from None
    await db.commit()
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})

@router.delete('/{project_id}/members/{member_id}', status_code=204)
async def revoke(project_id: UUID, member_id: UUID, actor: Actor, db: Db):
    try:
        await access.revoke_member(db, project_id=project_id, actor_id=actor.user_id, member_id=member_id)
    except access.ProjectAccessDenied:
        raise missing() from None
    await db.commit()
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})


def graph_summary(row):
    return {'revision': row.revision, 'graph': row.graph} if row is not None else {'revision': 0, 'graph': None}


@router.get('/{project_id}/graph')
async def read_graph(project_id: UUID, actor: Actor, db: Db):
    try:
        row = await graphs.read_graph(db, project_id=project_id, actor_id=actor.user_id)
    except access.ProjectAccessDenied:
        raise missing() from None
    return graph_summary(row)


@router.put('/{project_id}/graph')
async def save_graph(project_id: UUID, payload: graphs.SaveProjectGraph, actor: Actor, db: Db):
    try:
        row = await graphs.save_graph(db, project_id=project_id, actor_id=actor.user_id, payload=payload)
    except access.ProjectAccessDenied:
        raise missing() from None
    except access.ProjectAccessConflict:
        raise HTTPException(409, 'Graph changed; reload its latest revision', headers={'Cache-Control': 'no-store'}) from None
    result = graph_summary(row)
    await db.commit()
    return result


def run_summary(row):
    return {'run_id': row.run_id, 'revision': row.revision, 'status': row.status, 'output_text': row.output_text}


@router.post('/{project_id}/runs', status_code=202)
async def queue_graph_run(project_id: UUID, payload: graphs.QueueProjectGraph, actor: Actor, db: Db):
    if not graphs.project_queue_enabled():
        raise missing()
    try:
        row = await graphs.queue_run(db, project_id=project_id, actor_id=actor.user_id, payload=payload)
    except access.ProjectAccessDenied:
        raise missing() from None
    except access.ProjectAccessConflict:
        raise HTTPException(409, 'Run conflicts with an existing request or the project queue is full',
                            headers={'Cache-Control': 'no-store'}) from None
    result = run_summary(row)
    await db.commit()
    return result


@router.get('/{project_id}/runs/{run_id}')
async def get_graph_run(project_id: UUID, run_id: UUID, actor: Actor, db: Db):
    if not graphs.project_queue_enabled():
        raise missing()
    try:
        return run_summary(await graphs.read_run(db, project_id=project_id, actor_id=actor.user_id, run_id=run_id))
    except access.ProjectAccessDenied:
        raise missing() from None


class GrantCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: UUID
    hours: Annotated[int, Field(ge=1, le=72, strict=True)] = 24


@router.post('/{project_id}/run-grants', status_code=201)
async def issue_run_grant(project_id: UUID, payload: GrantCreate, actor: Actor, db: Db):
    try:
        grant, secret = await grants.issue(db, project_id=project_id, owner_id=actor.user_id,
                                           user_id=payload.user_id, hours=payload.hours)
    except access.ProjectAccessDenied:
        raise missing() from None
    result = {'grant_id': grant.grant_id, 'user_id': grant.user_id, 'expires_at': grant.expires_at, 'token': secret}
    await db.commit()
    return result


@router.delete('/{project_id}/run-grants/{grant_id}', status_code=204)
async def revoke_run_grant(project_id: UUID, grant_id: UUID, actor: Actor, db: Db):
    try:
        await grants.revoke(db, project_id=project_id, owner_id=actor.user_id, grant_id=grant_id)
    except access.ProjectAccessDenied:
        raise missing() from None
    await db.commit()
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})


Bearer = Annotated[HTTPAuthorizationCredentials | None, Security(HTTPBearer(auto_error=False))]


async def require_run_grant(db: AsyncSession, project_id: UUID, auth: HTTPAuthorizationCredentials | None):
    if not graphs.project_queue_enabled():
        raise missing()
    grant = await grants.lookup(db, project_id, auth.credentials) if auth is not None else None
    if grant is None:
        raise HTTPException(401, 'Valid project run token required',
                            headers={'Cache-Control': 'no-store', 'WWW-Authenticate': 'Bearer'})
    return grant


@router.post('/{project_id}/automation/runs', status_code=202)
async def queue_automation_run(project_id: UUID, payload: graphs.QueueProjectGraph, auth: Bearer, db: Db):
    grant = await require_run_grant(db, project_id, auth)
    try:
        row = await graphs.queue_run(db, project_id=project_id, actor_id=grant.user_id,
                                     grant_id=grant.grant_id, payload=payload)
    except access.ProjectAccessDenied:
        raise missing() from None
    except access.ProjectAccessConflict:
        raise HTTPException(409, 'Run conflicts with an existing request or the project queue is full',
                            headers={'Cache-Control': 'no-store'}) from None
    result = run_summary(row)
    await db.commit()
    return result


@router.get('/{project_id}/automation/runs/{run_id}')
async def get_automation_run(project_id: UUID, run_id: UUID, auth: Bearer, db: Db):
    grant = await require_run_grant(db, project_id, auth)
    try:
        row = await graphs.read_run(db, project_id=project_id, actor_id=grant.user_id, run_id=run_id)
    except access.ProjectAccessDenied:
        raise missing() from None
    if row.grant_id != grant.grant_id:
        raise missing()
    return run_summary(row)
