"""Add world session tables for AI collaboration

Revision ID: add_world_session
Revises: 20250119_performance_indexes
Create Date: 2025-09-12
"""

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers
revision = "add_world_session"
down_revision = "20250119_performance_indexes"
branch_labels = None
depends_on = None


def upgrade():
    """Create world session related tables"""

    # Create enum types (if they don't exist)
    connection = op.get_bind()

    # Check and create sessiontype
    result = connection.execute(sa.text("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'sessiontype')"))
    if not result.scalar():
        op.execute("CREATE TYPE sessiontype AS ENUM ('private', 'public', 'invite_only')")

    # Check and create participanttype
    result = connection.execute(sa.text("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'participanttype')"))
    if not result.scalar():
        op.execute("CREATE TYPE participanttype AS ENUM ('user', 'ai', 'remote_user', 'remote_ai')")

    # Check and create turnaction
    result = connection.execute(sa.text("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'turnaction')"))
    if not result.scalar():
        op.execute("CREATE TYPE turnaction AS ENUM ('complete', 'invoke_ai', 'continue', 'delegate')")

    # Create world_sessions table
    op.create_table(
        "world_sessions",
        sa.Column("session_id", postgresql.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.String(1000), nullable=True),
        sa.Column(
            "session_type",
            postgresql.ENUM("private", "public", "invite_only", name="sessiontype"),
            nullable=False,
            default="private",
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("max_participants", sa.Integer(), default=10),
        sa.Column("is_active", sa.Boolean(), default=True),
        sa.Column("private_config", sa.JSON(), default=dict),
        sa.Column("public_config", sa.JSON(), default=dict),
        sa.Column("session_metadata", sa.JSON(), default=dict),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), onupdate=sa.func.now()),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["owner_id"], ["users.user_id"], ondelete="CASCADE"),
    )

    # Create session_participants table
    op.create_table(
        "session_participants",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("participant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "participant_type",
            postgresql.ENUM("user", "ai", "remote_user", "remote_ai", name="participanttype"),
            nullable=False,
        ),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("role", sa.String(100), nullable=True),
        sa.Column("avatar_url", sa.String(500), nullable=True),
        sa.Column("permissions", sa.JSON(), default=dict),
        sa.Column("is_online", sa.Boolean(), default=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("joined_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("ai_config", sa.JSON(), default=dict),
        sa.ForeignKeyConstraint(["session_id"], ["world_sessions.session_id"], ondelete="CASCADE"),
        sa.UniqueConstraint("session_id", "participant_id", name="uq_session_participant"),
    )

    # Create session_history table
    op.create_table(
        "session_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "sender_type",
            postgresql.ENUM("user", "ai", "remote_user", "remote_ai", name="participanttype"),
            nullable=False,
        ),
        sa.Column("sender_name", sa.String(255), nullable=True),
        sa.Column("message_type", sa.String(50), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("channel_id", sa.Integer(), nullable=True),
        sa.Column("session_metadata", sa.JSON(), default=dict),
        sa.Column("timestamp", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["session_id"], ["world_sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["channel_id"], ["session_channels.id"], ondelete="SET NULL"),
    )

    # Create session_channels table (for future public sessions)
    op.create_table(
        "session_channels",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel_name", sa.String(255), nullable=False),
        sa.Column("channel_type", sa.String(50), nullable=False),
        sa.Column("participants", sa.JSON(), nullable=False, default=list),
        sa.Column("is_private", sa.Boolean(), default=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["session_id"], ["world_sessions.session_id"], ondelete="CASCADE"),
    )

    # Create indexes for performance
    op.create_index("idx_world_sessions_owner", "world_sessions", ["owner_id"])
    op.create_index("idx_world_sessions_active", "world_sessions", ["is_active"])
    op.create_index("idx_world_sessions_type", "world_sessions", ["session_type"])

    op.create_index("idx_session_participants_session", "session_participants", ["session_id"])
    op.create_index("idx_session_participants_type", "session_participants", ["participant_type"])

    op.create_index("idx_session_history_session", "session_history", ["session_id"])
    op.create_index("idx_session_history_timestamp", "session_history", ["timestamp"])

    op.create_index("idx_session_channels_session", "session_channels", ["session_id"])


def downgrade():
    """Drop world session related tables"""

    # Drop indexes
    op.drop_index("idx_session_channels_session")
    op.drop_index("idx_session_history_timestamp")
    op.drop_index("idx_session_history_session")
    op.drop_index("idx_session_participants_type")
    op.drop_index("idx_session_participants_session")
    op.drop_index("idx_world_sessions_type")
    op.drop_index("idx_world_sessions_active")
    op.drop_index("idx_world_sessions_owner")

    # Drop tables
    op.drop_table("session_channels")
    op.drop_table("session_history")
    op.drop_table("session_participants")
    op.drop_table("world_sessions")

    # Drop enum types
    op.execute("DROP TYPE IF EXISTS turnaction")
    op.execute("DROP TYPE IF EXISTS participanttype")
    op.execute("DROP TYPE IF EXISTS sessiontype")
