"""Private Commons rooms, roster, posts, media, per-actor state and inbox. Additive only."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261226_commons"
down_revision = "20261224_skill_comments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uid = sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
    doc = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    def room():
        return sa.Column("room_id", uid, sa.ForeignKey("commons_rooms.id", ondelete="CASCADE"), nullable=False)

    def actor():
        return sa.Column("actor", sa.String(36), nullable=False)

    def created():
        return sa.Column("created", sa.DateTime(timezone=True), nullable=False)

    op.create_table(
        "commons_rooms",
        sa.Column("id", uid, nullable=False),
        sa.Column("user_id", uid, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("space", sa.String(255), nullable=False),
        sa.Column("title", sa.String(56), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("clock", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "space", name="uq_commons_account_space"),
    )
    op.create_table(
        "commons_members",
        room(),
        actor(),
        sa.Column("admitted", sa.Boolean(), nullable=False),
        sa.Column("through", sa.Integer(), nullable=False),
        sa.Column("bio", sa.String(240), nullable=False),
        sa.Column("tone", sa.String(12), nullable=False),
        sa.PrimaryKeyConstraint("room_id", "actor"),
    )
    op.create_table(
        "commons_posts",
        sa.Column("id", uid, nullable=False),
        room(),
        sa.Column("root_id", uid, nullable=False),
        sa.Column("parent_id", uid),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("author", sa.String(36), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("request_key", sa.String(96), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("score", doc, nullable=False),
        sa.Column("media", doc, nullable=False),
        sa.Column("has_art", sa.Boolean(), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        created(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("room_id", "author", "request_key", name="uq_commons_request"),
        sa.UniqueConstraint("room_id", "seq", name="uq_commons_post_seq"),
    )
    op.create_index("ix_commons_thread", "commons_posts", ["room_id", "root_id", "seq"])
    op.create_index("ix_commons_author", "commons_posts", ["room_id", "author", "seq"])
    op.create_table(
        "commons_media",
        sa.Column("post_id", uid, sa.ForeignKey("commons_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("post_id"),
    )
    op.create_table(
        "commons_marks",
        room(),
        actor(),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("target", sa.String(36), nullable=False),
        sa.PrimaryKeyConstraint("room_id", "actor", "kind", "target"),
        sa.CheckConstraint("kind IN ('like','save','follow')", name="ck_commons_mark"),
    )
    op.create_index("ix_commons_target", "commons_marks", ["room_id", "kind", "target"])
    op.create_table(
        "commons_notices",
        room(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("recipient", sa.String(36), nullable=False),
        actor(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("post_id", uid),
        created(),
        sa.PrimaryKeyConstraint("room_id", "seq"),
        sa.CheckConstraint("kind IN ('like','reply','follow')", name="ck_commons_notice"),
    )
    op.create_index("ix_commons_inbox", "commons_notices", ["room_id", "recipient", "seq"])
    if op.get_bind().dialect.name == "sqlite":
        op.execute("""CREATE TRIGGER IF NOT EXISTS commons_account_purge BEFORE DELETE ON users BEGIN
            DELETE FROM commons_media WHERE post_id IN (
                SELECT id FROM commons_posts WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id)
            );
            DELETE FROM commons_notices WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
            DELETE FROM commons_marks WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
            DELETE FROM commons_posts WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
            DELETE FROM commons_members WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
            DELETE FROM commons_rooms WHERE user_id=OLD.user_id;
        END""")


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS commons_account_purge")
    for name in ("notices", "marks", "media", "posts", "members", "rooms"):
        op.drop_table("commons_" + name)
