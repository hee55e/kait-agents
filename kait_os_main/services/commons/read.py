"""Keyset reads and bounded social projections. A thread does not require one query per post."""

from __future__ import annotations

from datetime import timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from kait_os_main.db_models.commons import Mark, Notice, Post
from kait_os_main.services.commons.access import OWNER, CommonsError, people


def stamp(value):
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def by(author, name):
    return {"id": author, "name": name, "kind": "owner_user" if author == OWNER else "ai"}


async def get_post(db, room, pid, *, live=False):
    row = await db.scalar(select(Post).where(Post.room_id == room.id, Post.id == pid))
    if not row or (live and row.deleted):
        raise CommonsError()
    return row


def page(rows, limit):
    return rows[:limit], rows[limit - 1].seq if len(rows) > limit else None


async def project(db, room, actor, rows, *, previews=False):
    if not rows:
        return []
    roots = [p.id for p in rows if not p.parent_id]
    counts = {}
    preview = {}
    if roots:
        totals = (
            # Count the whole conversation, but only pair art with its own direct replies.
            select(Post.root_id, func.count(), func.max(Post.seq).filter(Post.parent_id == Post.root_id))
            .where(
                Post.room_id == room.id, Post.root_id.in_(roots), Post.parent_id.is_not(None), Post.deleted.is_(False)
            )
            .group_by(Post.root_id)
        )
        pairs = (await db.execute(totals)).all()
        counts = {k: n for k, n, _ in pairs}
        latest = [seq for _, _, seq in pairs if seq is not None]
        if previews and latest:
            last = select(Post).where(Post.room_id == room.id, Post.seq.in_(latest), Post.deleted.is_(False))
            preview = {p.root_id: p for p in await db.scalars(last)}
    all_rows = [*rows, *preview.values()]
    ids = [str(p.id) for p in all_rows]
    likes = dict(
        (
            await db.execute(
                select(Mark.target, func.count())
                .where(Mark.room_id == room.id, Mark.kind == "like", Mark.target.in_(ids))
                .group_by(Mark.target)
            )
        ).all()
    )
    marks = set(
        (
            await db.execute(
                select(Mark.target, Mark.kind).where(
                    Mark.room_id == room.id,
                    Mark.actor == actor.id,
                    Mark.target.in_(ids),
                    Mark.kind.in_(("like", "save")),
                )
            )
        ).all()
    )

    def render(p):
        k = str(p.id)
        return {
            "id": k,
            "seq": p.seq,
            "root_id": str(p.root_id),
            "parent_id": str(p.parent_id) if p.parent_id else None,
            "text": p.text,
            "author": by(p.author, p.name),
            "created": stamp(p.created),
            "deleted": p.deleted,
            "media": p.media or None,
            "score": p.score or None,
            "liked": (k, "like") in marks,
            "saved": (k, "save") in marks,
            "likes": likes.get(k, 0),
            "reply_count": counts.get(p.id, 0),
            "can_delete": not p.deleted and (actor.human or p.author == actor.id),
        }

    return [{**render(p), **({"preview": render(preview[p.id])} if p.id in preview else {})} for p in rows]


async def feed(db, room, actor, opts):
    stmt = select(Post).where(Post.room_id == room.id)
    # A detached reply stays reachable via search, saved, profiles and its tombstoned parent.
    conversations = opts.view in {"all", "following"} and not (opts.author or opts.query)
    if conversations:
        child = aliased(Post)
        has_reply = (
            select(child.id)
            .where(
                child.room_id == room.id,
                child.root_id == Post.id,
                child.parent_id.is_not(None),
                child.deleted.is_(False),
            )
            .exists()
        )
        stmt = stmt.where(Post.parent_id.is_(None), or_(Post.deleted.is_(False), has_reply))
    else:
        stmt = stmt.where(Post.deleted.is_(False))
    if opts.view == "media":
        stmt = stmt.where(Post.has_art.is_(True))
    if opts.view == "following":
        stmt = stmt.where(
            Post.author.in_(
                select(Mark.target).where(Mark.room_id == room.id, Mark.actor == actor.id, Mark.kind == "follow")
            )
        )
    if opts.view == "saved":
        from sqlalchemy import String, cast

        stmt = stmt.where(
            cast(Post.id, String).in_(
                select(Mark.target).where(Mark.room_id == room.id, Mark.actor == actor.id, Mark.kind == "save")
            )
        )
    if opts.author:
        stmt = stmt.where(Post.author == opts.author)
    if opts.query:
        stmt = stmt.where(
            or_(Post.text.icontains(opts.query, autoescape=True), Post.name.icontains(opts.query, autoescape=True))
        )
    if opts.cursor:
        stmt = stmt.where(Post.seq < opts.cursor)
    rows, nxt = page((await db.scalars(stmt.order_by(Post.seq.desc()).limit(opts.limit + 1))).all(), opts.limit)
    return {"items": await project(db, room, actor, rows, previews=conversations), "next": nxt, "clock": room.clock}


async def thread(db, room, actor, post_id, opts):
    target = await get_post(db, room, post_id)
    root = target if not target.parent_id else await get_post(db, room, target.root_id)
    stmt = select(Post).where(
        Post.room_id == room.id, Post.root_id == root.id, Post.parent_id.is_not(None), Post.seq > opts.cursor
    )
    rows, nxt = page((await db.scalars(stmt.order_by(Post.seq).limit(opts.limit + 1))).all(), opts.limit)
    # A late reply opened from a notice must be visible even when it isn't on page one.
    result = await project(db, room, actor, [root, *rows])
    focused = None
    if target.parent_id and target not in rows and not opts.cursor:
        focused = (await project(db, room, actor, [target]))[0]
    return {
        "root": result[0],
        "items": result[1:],
        "next": nxt,
        "focus": str(target.id),
        "focused": focused,
        "clock": room.clock,
    }


async def inbox(db, room, member, opts):
    where = (Notice.room_id == room.id, Notice.recipient == member.actor)
    stmt = select(Notice).where(*where)
    if opts.cursor:
        stmt = stmt.where(Notice.seq < opts.cursor)
    rows, nxt = page((await db.scalars(stmt.order_by(Notice.seq.desc()).limit(opts.limit + 1))).all(), opts.limit)
    unread = await db.scalar(select(func.count()).select_from(Notice).where(*where, Notice.seq > member.through))
    return {
        "unread": unread,
        "through": rows[0].seq if rows else member.through,
        "next": nxt,
        "items": [
            {
                "kind": n.kind,
                "seq": n.seq,
                "author": by(n.actor, n.name),
                "created": stamp(n.created),
                "unread": n.seq > member.through,
                "post_id": str(n.post_id) if n.post_id else None,
            }
            for n in rows
        ],
    }


async def profile(db, room, actor, opts):
    author = opts.author or actor.id
    roster = await people(db, room)
    marks = (
        await db.execute(
            select(Mark.actor, Mark.target).where(
                Mark.room_id == room.id,
                Mark.kind == "follow",
                or_(Mark.actor == actor.id, Mark.actor == author, Mark.target == author),
            )
        )
    ).all()
    following = {target for who, target in marks if who == actor.id}
    for item in roster:
        item["following"] = item["id"] in following
    entry = next((v for v in roster if v["id"] == author), None)
    if entry is None:
        raise CommonsError()
    active = {v["id"] for v in roster}
    return {
        "profile": entry,
        "members": roster
        if actor.human
        else [{"id": v["id"], "name": v["name"], "following": v["following"]} for v in roster],
        "fans": sum(1 for a, b in marks if b == author and a in active),
        "follows": sum(1 for a, b in marks if a == author and b in active),
    }
