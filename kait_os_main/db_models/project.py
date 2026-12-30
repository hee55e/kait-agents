"""Persistent product-project identity and human/agent account membership.

A project is not a filesystem index, a Studio workspace layout, or a user.
The owner is recorded only on Project; membership rows never grant ownership.
"""

import uuid

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, func

from .database import Base
from .types import UUIDType


class Project(Base):
    __tablename__ = "projects"

    project_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False)
    name = Column(String(120), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (Index("ix_projects_owner", "owner_user_id"),)


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id = Column(UUIDType(), ForeignKey("projects.project_id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True)
    role = Column(String(16), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("role IN ('manager', 'member')", name="ck_project_members_role"),
        Index("ix_project_members_user", "user_id"),
    )


class ProjectInvitation(Base):
    __tablename__ = "project_invitations"

    invitation_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    project_id = Column(UUIDType(), ForeignKey("projects.project_id", ondelete="CASCADE"), nullable=False)
    invitee_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False)
    role = Column(String(16), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("role IN ('manager', 'member')", name="ck_project_invitations_role"),
        CheckConstraint("accepted_at IS NULL OR cancelled_at IS NULL", name="ck_project_invitations_finality"),
        Index("ix_project_invitations_invitee", "invitee_user_id", "project_id"),
    )


class ProjectAuditEvent(Base):
    __tablename__ = "project_audit_events"

    event_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    project_id = Column(UUIDType(), ForeignKey("projects.project_id", ondelete="CASCADE"), nullable=False)
    actor_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False)
    subject_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=True)
    action = Column(String(32), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (Index("ix_project_audit_events_project_time", "project_id", "created_at"),)


class ProjectGraphRevision(Base):
    __tablename__ = 'project_graph_revisions'

    project_id = Column(UUIDType(), ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True)
    revision = Column(Integer, primary_key=True)
    actor_user_id = Column(UUIDType(), ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False)
    graph = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ProjectGraphRun(Base):
    __tablename__ = 'project_graph_runs'

    project_id = Column(UUIDType(), primary_key=True)
    run_id = Column(UUIDType(), primary_key=True)
    revision = Column(Integer, nullable=False)
    actor_user_id = Column(UUIDType(), ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False)
    status = Column(String(16), nullable=False, default='queued')
    grant_id = Column(UUIDType(), nullable=True)
    input_text = Column(Text, nullable=False)
    output_text = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(('project_id', 'revision'), ('project_graph_revisions.project_id', 'project_graph_revisions.revision'), ondelete='CASCADE'),
        CheckConstraint("status IN ('queued', 'succeeded', 'denied', 'invalid')", name='ck_project_graph_run_status'),
        Index('ix_project_graph_runs_queue', 'status', 'created_at'),
    )


class ProjectRunGrant(Base):
    __tablename__ = 'project_run_grants'

    project_id = Column(UUIDType(), ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True)
    grant_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False)
    token_digest = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index('ix_project_run_grants_user', 'project_id', 'user_id'),)


class ProjectSpendBudget(Base):
    __tablename__ = 'project_spend_budgets'

    project_id = Column(UUIDType(), ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True)
    hard_limit_microusd = Column(BigInteger, nullable=False)
    committed_microusd = Column(BigInteger, nullable=False, default=0)
    enabled = Column(Boolean, nullable=False, default=False)

    __table_args__ = (CheckConstraint('committed_microusd >= 0 AND committed_microusd <= hard_limit_microusd',
                                     name='ck_project_spend_limit'),)


class ProjectProviderAttempt(Base):
    __tablename__ = 'project_provider_attempts'

    project_id = Column(UUIDType(), primary_key=True)
    run_id = Column(UUIDType(), primary_key=True)
    reserved_microusd = Column(BigInteger, nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(('project_id', 'run_id'), ('project_graph_runs.project_id', 'project_graph_runs.run_id'),
                             ondelete='RESTRICT'),
        CheckConstraint('reserved_microusd > 0', name='ck_project_provider_reservation'),
    )
