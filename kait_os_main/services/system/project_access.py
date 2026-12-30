"""Server-side project role resolution, shared by future Studio and API entrypoints."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models import Project, ProjectAuditEvent, ProjectInvitation, ProjectMember, User
from kait_os_main.db_models.project import ProjectGraphRun, ProjectRunGrant


class ProjectRole(StrEnum):
    OWNER = "owner"
    MANAGER = "manager"
    MEMBER = "member"


async def resolve_project_role(db: AsyncSession, *, project_id: UUID, actor_id: UUID) -> ProjectRole | None:
    """Read current account and membership; never grant access via platform admin status."""
    result = await db.execute(
        select(Project.owner_user_id, ProjectMember.role)
        .select_from(Project)
        .join(User, and_(User.user_id == actor_id, User.is_active.is_(True)))
        .outerjoin(
            ProjectMember,
            and_(
                ProjectMember.project_id == Project.project_id,
                ProjectMember.user_id == actor_id,
                ProjectMember.revoked_at.is_(None),
            ),
        )
        .where(Project.project_id == project_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    owner_user_id, member_role = row
    if owner_user_id == actor_id:
        return ProjectRole.OWNER
    if member_role in (ProjectRole.MANAGER, ProjectRole.MEMBER):
        return ProjectRole(member_role)
    return None


class ProjectAccessDenied(Exception):
    """Missing or unauthorized project resource."""


class ProjectAccessConflict(Exception):
    """Requested membership transition is already in effect."""


async def _serialize_membership_write(db: AsyncSession, project_id: UUID) -> None:
    # Acquire a transactional write lock on the same project before evaluating
    # invitations or changing roles. UPDATE works on SQLite and PostgreSQL.
    locked = await db.execute(
        update(Project).where(Project.project_id == project_id)
        .values(name=Project.name).returning(Project.project_id)
    )
    if locked.scalar_one_or_none() is None:
        raise ProjectAccessDenied()


def _audit(db: AsyncSession, project_id: UUID, actor_id: UUID, action: str, subject_id: UUID | None = None) -> None:
    db.add(ProjectAuditEvent(project_id=project_id, actor_user_id=actor_id, subject_user_id=subject_id, action=action))


async def create_project(db: AsyncSession, *, actor_id: UUID, name: str) -> Project:
    project = Project(owner_user_id=actor_id, name=name)
    db.add(project)
    await db.flush()
    _audit(db, project.project_id, actor_id, "project.created")
    return project


async def invite_member(
    db: AsyncSession, *, project_id: UUID, actor_id: UUID, invitee_id: UUID, role: ProjectRole,
) -> ProjectInvitation:
    if actor_id == invitee_id or role not in (ProjectRole.MANAGER, ProjectRole.MEMBER):
        raise ProjectAccessDenied()
    await _serialize_membership_write(db, project_id)
    if await resolve_project_role(db, project_id=project_id, actor_id=actor_id) != ProjectRole.OWNER:
        raise ProjectAccessDenied()
    active_invitee = await db.scalar(select(User.user_id).where(User.user_id == invitee_id, User.is_active.is_(True)))
    if active_invitee is None:
        raise ProjectAccessDenied()
    if await resolve_project_role(db, project_id=project_id, actor_id=invitee_id) is not None:
        raise ProjectAccessConflict()
    now = datetime.now(UTC)
    await _cancel_open_invites(db, project_id, invitee_id, now)
    invitation = ProjectInvitation(project_id=project_id, invitee_user_id=invitee_id, role=role,
                                   expires_at=now + timedelta(days=3))
    db.add(invitation)
    _audit(db, project_id, actor_id, "invitation.created", invitee_id)
    await db.flush()
    return invitation


async def _cancel_open_invites(db: AsyncSession, project_id: UUID, invitee_id: UUID, now: datetime) -> None:
    await db.execute(update(ProjectInvitation).where(
        ProjectInvitation.project_id == project_id,
        ProjectInvitation.invitee_user_id == invitee_id,
        ProjectInvitation.accepted_at.is_(None),
        ProjectInvitation.cancelled_at.is_(None),
    ).values(cancelled_at=now))


async def accept_invitation(
    db: AsyncSession, *, project_id: UUID, actor_id: UUID, invitation_id: UUID,
) -> ProjectRole:
    await _serialize_membership_write(db, project_id)
    active_actor = await db.scalar(select(User.user_id).where(User.user_id == actor_id, User.is_active.is_(True)))
    if active_actor is None:
        raise ProjectAccessDenied()
    now = datetime.now(UTC)
    claimed = await db.execute(update(ProjectInvitation).where(
        ProjectInvitation.invitation_id == invitation_id,
        ProjectInvitation.project_id == project_id,
        ProjectInvitation.invitee_user_id == actor_id,
        ProjectInvitation.expires_at > now,
        ProjectInvitation.accepted_at.is_(None),
        ProjectInvitation.cancelled_at.is_(None),
    ).values(accepted_at=now).returning(ProjectInvitation.role))
    role = claimed.scalar_one_or_none()
    if role is None:
        raise ProjectAccessDenied()
    member = await db.get(ProjectMember, (project_id, actor_id))
    if member is None:
        db.add(ProjectMember(project_id=project_id, user_id=actor_id, role=role))
    else:
        member.role = role
        member.revoked_at = None
    _audit(db, project_id, actor_id, "invitation.accepted", actor_id)
    return ProjectRole(role)


async def revoke_member(db: AsyncSession, *, project_id: UUID, actor_id: UUID, member_id: UUID) -> None:
    await _serialize_membership_write(db, project_id)
    if actor_id == member_id or await resolve_project_role(db, project_id=project_id, actor_id=actor_id) != ProjectRole.OWNER:
        raise ProjectAccessDenied()
    now = datetime.now(UTC)
    await _cancel_open_invites(db, project_id, member_id, now)
    await db.execute(update(ProjectMember).where(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id == member_id,
        ProjectMember.revoked_at.is_(None),
    ).values(revoked_at=now))
    await _deny_queued_runs(db, project_id, member_id)
    _audit(db, project_id, actor_id, "member.revoked", member_id)


async def change_member_role(
    db: AsyncSession, *, project_id: UUID, actor_id: UUID, member_id: UUID, role: ProjectRole,
) -> None:
    if actor_id == member_id or role not in (ProjectRole.MANAGER, ProjectRole.MEMBER):
        raise ProjectAccessDenied()
    await _serialize_membership_write(db, project_id)
    if await resolve_project_role(db, project_id=project_id, actor_id=actor_id) != ProjectRole.OWNER:
        raise ProjectAccessDenied()
    member = await db.get(ProjectMember, (project_id, member_id))
    if member is None or member.revoked_at is not None:
        raise ProjectAccessDenied()
    if member.role != role:
        if role == ProjectRole.MEMBER:
            await _deny_queued_runs(db, project_id, member_id)
        member.role = role
        _audit(db, project_id, actor_id, f'member.role.{role}', member_id)


async def _deny_queued_runs(db: AsyncSession, project_id: UUID, member_id: UUID) -> None:
    await db.execute(update(ProjectRunGrant).where(
        ProjectRunGrant.project_id == project_id, ProjectRunGrant.user_id == member_id,
        ProjectRunGrant.revoked_at.is_(None),
    ).values(revoked_at=datetime.now(UTC)))
    await db.execute(update(ProjectGraphRun).where(
        ProjectGraphRun.project_id == project_id,
        ProjectGraphRun.actor_user_id == member_id,
        ProjectGraphRun.status == 'queued',
    ).values(status='denied'))
