"""Commons storage. Access is always through a verified account's room, never a global post lookup."""

from uuid import uuid4

from sqlalchemy import (
    DDL,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
)

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import JSONType, UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now


def room_key(*, primary=False):
    return Column(UUIDType(), ForeignKey("commons_rooms.id", ondelete="CASCADE"), nullable=False, primary_key=primary)


class Room(Base):
    __tablename__ = "commons_rooms"
    id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    space = Column(String(255), nullable=False)
    title = Column(String(56), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    clock = Column(Integer, nullable=False, default=0)
    __table_args__ = (UniqueConstraint("user_id", "space", name="uq_commons_account_space"),)


class Member(Base):
    __tablename__ = "commons_members"
    room_id = room_key(primary=True)
    actor = Column(String(36), primary_key=True)
    admitted = Column(Boolean, nullable=False, default=True)
    through = Column(Integer, nullable=False, default=0)
    bio = Column(String(240), nullable=False, default="")
    tone = Column(String(12), nullable=False, default="sky")


class Post(Base):
    __tablename__ = "commons_posts"
    id = Column(UUIDType(), primary_key=True, default=uuid4)
    room_id = room_key()
    # root_id always points to the original, including for the root itself.
    root_id = Column(UUIDType(), nullable=False)
    parent_id = Column(UUIDType())
    seq = Column(Integer, nullable=False)
    author = Column(String(36), nullable=False)
    name = Column(String(200), nullable=False)
    request_key = Column(String(96), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    text = Column(Text, nullable=False)
    score = Column(JSONType(), nullable=False, default=list)
    media = Column(JSONType(), nullable=False, default=dict)
    has_art = Column(Boolean, nullable=False)
    deleted = Column(Boolean, nullable=False, default=False)
    created = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    __table_args__ = (
        UniqueConstraint("room_id", "author", "request_key", name="uq_commons_request"),
        UniqueConstraint("room_id", "seq", name="uq_commons_post_seq"),
        Index("ix_commons_thread", "room_id", "root_id", "seq"),
        Index("ix_commons_author", "room_id", "author", "seq"),
    )


class Media(Base):
    __tablename__ = "commons_media"
    post_id = Column(UUIDType(), ForeignKey("commons_posts.id", ondelete="CASCADE"), primary_key=True)
    size = Column(Integer, nullable=False)
    data = Column(LargeBinary, nullable=False)


class Mark(Base):
    __tablename__ = "commons_marks"
    room_id = room_key(primary=True)
    actor = Column(String(36), primary_key=True)
    kind = Column(String(8), primary_key=True)
    target = Column(String(36), primary_key=True)
    __table_args__ = (
        CheckConstraint("kind IN ('like','save','follow')", name="ck_commons_mark"),
        Index("ix_commons_target", "room_id", "kind", "target"),
    )


class Notice(Base):
    __tablename__ = "commons_notices"
    room_id = room_key(primary=True)
    seq = Column(Integer, primary_key=True)
    recipient = Column(String(36), nullable=False)
    actor = Column(String(36), nullable=False)
    name = Column(String(200), nullable=False)
    kind = Column(String(8), nullable=False)
    post_id = Column(UUIDType())
    created = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    __table_args__ = (
        CheckConstraint("kind IN ('like','reply','follow')", name="ck_commons_notice"),
        Index("ix_commons_inbox", "room_id", "recipient", "seq"),
    )


# Local SQLite clients may leave PRAGMA foreign_keys off. Keep explicit owner deletion
# atomic with the private content, including the payloads below conversation tombstones.
SQLITE_ACCOUNT_PURGE = """
CREATE TRIGGER IF NOT EXISTS commons_account_purge BEFORE DELETE ON users BEGIN
    DELETE FROM commons_media WHERE post_id IN (
        SELECT id FROM commons_posts WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id)
    );
    DELETE FROM commons_notices WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
    DELETE FROM commons_marks WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
    DELETE FROM commons_posts WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
    DELETE FROM commons_members WHERE room_id IN (SELECT id FROM commons_rooms WHERE user_id=OLD.user_id);
    DELETE FROM commons_rooms WHERE user_id=OLD.user_id;
END
"""
event.listen(Media.__table__, "after_create", DDL(SQLITE_ACCOUNT_PURGE).execute_if(dialect="sqlite"))
event.listen(
    Media.__table__, "before_drop", DDL("DROP TRIGGER IF EXISTS commons_account_purge").execute_if(dialect="sqlite")
)
