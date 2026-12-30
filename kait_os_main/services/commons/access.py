"""The owner chooses membership; an editable category can only narrow it."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.intelligence_taxonomy import parse_category_path
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.commons import Member, Notice, Room
from kait_os_main.db_models.user import User
from kait_os_main.schemas.commons import Roster

OWNER = "owner"
MAX_ROOMS = 48


class CommonsError(ValueError):
    def __init__(self, code="not_found", status=404):
        self.code = code
        self.status = status
        super().__init__(code)


def category(value):
    try:
        return ".".join(parse_category_path(value))
    except ValueError:
        return ""


def parent(path):
    return path.rpartition(".")[0] or path


def inside(path, space):
    return bool(space) and (path == space or path.startswith(space + "."))


@dataclass(frozen=True)
class Actor:
    account: UUID
    id: str
    name: str
    path: str

    @property
    def human(self):
        return self.id == OWNER

    def public(self):
        return {"id": self.id, "name": self.name, "kind": "owner_user" if self.human else "ai"}


async def identity(db, account: UUID, ai: UUID | None, *, lock=False) -> Actor:
    # Personal account fields (including legal name and email) are not Commons profile data.
    if ai is None:
        check = select(User.is_active).where(User.user_id == account)
        active = await db.scalar(check.with_for_update(read=True) if lock else check)
        if not active:
            raise CommonsError("account_unavailable", 403)
        return Actor(account, OWNER, "Owner", "")
    stmt = (
        select(AIInstance.name, AIInstance.category)
        .join(User, User.user_id == AIInstance.user_id)
        .where(
            AIInstance.user_id == account,
            AIInstance.ai_instance_id == ai,
            AIInstance.is_active.is_(True),
            User.is_active.is_(True),
        )
    )
    if lock:
        stmt = stmt.with_for_update(read=True)
    row = (await db.execute(stmt)).one_or_none()
    if not row or not (path := category(row.category)):
        raise CommonsError("actor_unavailable", 403)
    return Actor(account, str(ai), row.name[:200], path)


async def directory(db, account: UUID):
    result = await db.execute(
        select(AIInstance.ai_instance_id, AIInstance.name, AIInstance.category)
        .where(AIInstance.user_id == account, AIInstance.is_active.is_(True))
        .order_by(AIInstance.category, AIInstance.name, AIInstance.ai_instance_id)
    )
    return [
        {"id": str(i), "name": n[:200], "category": path, "parent": parent(path)}
        for i, n, c in result
        if (path := category(c))
    ]


async def configure(db: AsyncSession, account: UUID, req: Roster):
    # Only called by the authenticated owner adapter. Lock before checking roster/version.
    # Also serialize concurrent *new* spaces for the same account before applying its quota.
    if req.version == 0:
        active = await db.scalar(select(User.is_active).where(User.user_id == account).with_for_update())
        if not active:
            raise CommonsError("account_unavailable", 403)
    if category(req.space) != req.space:
        raise CommonsError("invalid_space", 422)
    await db.execute(update(Room).where(Room.user_id == account, Room.space == req.space).values(version=Room.version))
    room = await db.scalar(
        select(Room).where(Room.user_id == account, Room.space == req.space).execution_options(populate_existing=True)
    )
    if (room.version if room else 0) != req.version:
        raise CommonsError("version_conflict", 409)
    selected = set(map(str, req.members))
    rows = (
        await db.execute(
            select(AIInstance.ai_instance_id, AIInstance.category)
            .where(
                AIInstance.user_id == account,
                AIInstance.is_active.is_(True),
                AIInstance.ai_instance_id.in_(req.members),
            )
            .with_for_update(read=True)
        )
    ).all()
    if {str(k) for k, v in rows if inside(category(v), req.space)} != selected:
        raise CommonsError("invalid_members", 422)
    if not room:
        if not any(parent(category(v)) == req.space for _, v in rows):
            raise CommonsError("choose_parent", 422)
        if await db.scalar(select(func.count()).select_from(Room).where(Room.user_id == account)) >= MAX_ROOMS:
            raise CommonsError("room_limit", 409)
        room = Room(user_id=account, space=req.space, title=req.title, version=1)
        db.add(room)
        await db.flush()
    else:
        room.version += 1
        room.title = req.title
    selected.add(OWNER)
    members = (await db.scalars(select(Member).where(Member.room_id == room.id))).all()
    for m in members:
        admitted = m.actor in selected
        if m.admitted != admitted:
            m.through = room.clock
        m.admitted = admitted
        selected.discard(m.actor)
    for author in selected:
        db.add(Member(room_id=room.id, actor=author, through=room.clock))
    await db.flush()
    return {"space": room.space, "title": room.title, "version": room.version}


async def spaces(db, actor: Actor):
    actor = await identity(db, actor.account, None if actor.human else UUID(actor.id), lock=True)
    membership = (
        select(Room, Member)
        .join(Member, Room.id == Member.room_id)
        .where(Room.user_id == actor.account, Member.actor == actor.id, Member.admitted.is_(True))
        .order_by(Room.space)
        .limit(MAX_ROOMS)
        .with_for_update(read=True)
    )
    rooms = {
        r.id: {"space": r.space, "title": r.title, "version": r.version, "clock": r.clock, "unread": 0}
        for r, m in await db.execute(membership)
        if actor.human or inside(actor.path, r.space)
    }
    if rooms:
        counts = (
            select(Notice.room_id, func.count())
            .join(Member, (Notice.room_id == Member.room_id) & (Member.actor == Notice.recipient))
            .where(Notice.room_id.in_(rooms.keys()), Notice.recipient == actor.id, Notice.seq > Member.through)
            .group_by(Notice.room_id)
        )
        for rid, count in await db.execute(counts):
            rooms[rid]["unread"] = count
    preferred = parent(actor.path)
    items = sorted(rooms.values(), key=lambda r: (r["space"] != preferred, r["space"].count("."), r["space"]))
    return {"items": items, "self": actor.public()}


async def enter(db, actor: Actor, space: str, *, write=False):
    if not actor.human and not inside(actor.path, space):
        raise CommonsError()
    where = (Room.user_id == actor.account, Room.space == space)
    if write and db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Start the writer before testing admission;
        # taking a lock must not itself announce a public change.
        await db.execute(update(Room).where(*where).values(clock=Room.clock))
    row = (
        await db.execute(
            select(Room, Member)
            .join(Member, Room.id == Member.room_id)
            .where(*where, Member.actor == actor.id, Member.admitted.is_(True))
            .with_for_update(read=not write)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise CommonsError()
    # Never grant reads on a stale actor object. Coordinate with roster edits and transfers.
    current = await identity(db, actor.account, None if actor.human else UUID(actor.id), lock=True)
    if not current.human and not inside(current.path, space):
        raise CommonsError()
    return row


async def people(db, room, *, all_members=False):
    members = (await db.scalars(select(Member).where(Member.room_id == room.id, Member.admitted.is_(True)))).all()
    ids = [UUID(m.actor) for m in members if m.actor != OWNER]
    users = {
        str(k): name[:200]
        for k, name, v in await db.execute(
            select(AIInstance.ai_instance_id, AIInstance.name, AIInstance.category).where(
                AIInstance.ai_instance_id.in_(ids), AIInstance.user_id == room.user_id, AIInstance.is_active.is_(True)
            )
        )
        if inside(category(v), room.space)
    }
    users[OWNER] = "Owner"
    return [
        {
            "id": m.actor,
            "kind": "owner_user" if m.actor == OWNER else "ai",
            "name": users.get(m.actor, ""),
            "bio": m.bio,
            "tone": m.tone,
            "active": m.actor in users,
        }
        for m in members
        if m.actor in users or all_members
    ]
