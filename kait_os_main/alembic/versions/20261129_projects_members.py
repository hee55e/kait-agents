"""Add the product-project and account membership authority."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "20261129_projects_members"
down_revision = "20261125_portable_results"
branch_labels = None
depends_on = None


def upgrade():
    uid = sa.CHAR(36).with_variant(UUID(as_uuid=True), "postgresql")
    op.create_table(
        "projects",
        sa.Column("project_id", uid, primary_key=True),
        sa.Column("owner_user_id", uid, sa.ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_projects_owner", "projects", ["owner_user_id"])
    op.create_table(
        "project_members",
        sa.Column("project_id", uid, sa.ForeignKey("projects.project_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", uid, sa.ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('manager', 'member')", name="ck_project_members_role"),
    )
    op.create_index("ix_project_members_user", "project_members", ["user_id"])
    op.create_table(
        "project_invitations",
        sa.Column("invitation_id", uid, primary_key=True),
        sa.Column("project_id", uid, sa.ForeignKey("projects.project_id", ondelete="CASCADE"), nullable=False),
        sa.Column("invitee_user_id", uid, sa.ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("role IN ('manager', 'member')", name="ck_project_invitations_role"),
        sa.CheckConstraint("accepted_at IS NULL OR cancelled_at IS NULL", name="ck_project_invitations_finality"),
    )
    op.create_index("ix_project_invitations_invitee", "project_invitations", ["invitee_user_id", "project_id"])
    op.create_table(
        "project_audit_events",
        sa.Column("event_id", uid, primary_key=True),
        sa.Column("project_id", uid, sa.ForeignKey("projects.project_id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", uid, sa.ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("subject_user_id", uid, sa.ForeignKey("users.user_id", ondelete="RESTRICT")),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_project_audit_events_project_time", "project_audit_events", ["project_id", "created_at"])


    op.create_table(
        'project_graph_revisions',
        sa.Column('project_id', uid, sa.ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('revision', sa.Integer(), primary_key=True),
        sa.Column('actor_user_id', uid, sa.ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False),
        sa.Column('graph', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        'project_run_grants',
        sa.Column('project_id', uid, sa.ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('grant_id', uid, primary_key=True),
        sa.Column('user_id', uid, sa.ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False),
        sa.Column('token_digest', sa.String(64), nullable=False, unique=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_project_run_grants_user', 'project_run_grants', ['project_id', 'user_id'])
    op.create_table(
        'project_graph_runs',
        sa.Column('project_id', uid, primary_key=True),
        sa.Column('run_id', uid, primary_key=True),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('actor_user_id', uid, sa.ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('grant_id', uid),
        sa.Column('input_text', sa.Text(), nullable=False),
        sa.Column('output_text', sa.Text()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(('project_id', 'revision'), ('project_graph_revisions.project_id', 'project_graph_revisions.revision'), ondelete='CASCADE'),
        sa.CheckConstraint("status IN ('queued', 'succeeded', 'denied', 'invalid')", name='ck_project_graph_run_status'),
    )
    op.create_index('ix_project_graph_runs_queue', 'project_graph_runs', ['status', 'created_at'])

    op.create_table(
        'project_spend_budgets',
        sa.Column('project_id', uid, sa.ForeignKey('projects.project_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('hard_limit_microusd', sa.BigInteger(), nullable=False),
        sa.Column('committed_microusd', sa.BigInteger(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.CheckConstraint('committed_microusd >= 0 AND committed_microusd <= hard_limit_microusd',
                           name='ck_project_spend_limit'),
    )
    op.create_table(
        'project_provider_attempts',
        sa.Column('project_id', uid, primary_key=True),
        sa.Column('run_id', uid, primary_key=True),
        sa.Column('reserved_microusd', sa.BigInteger(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(('project_id', 'run_id'), ('project_graph_runs.project_id', 'project_graph_runs.run_id'),
                                ondelete='RESTRICT'),
        sa.CheckConstraint('reserved_microusd > 0', name='ck_project_provider_reservation'),
    )

def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM projects LIMIT 1")).first():
        raise RuntimeError("Projects exist; use an approved backup or forward fix, not a lossy downgrade.")
    op.drop_table('project_provider_attempts')
    op.drop_table('project_spend_budgets')
    op.drop_table('project_graph_runs')
    op.drop_table('project_run_grants')
    op.drop_table('project_graph_revisions')
    op.drop_table("project_audit_events")
    op.drop_table("project_invitations")
    op.drop_table("project_members")
    op.drop_table("projects")
