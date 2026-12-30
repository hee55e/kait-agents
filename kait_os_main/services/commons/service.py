"""A room is the write serialization boundary; the caller owns commit/rollback."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.commons import Mark, Media, Notice, Post
from kait_os_main.schemas.commons import READS, Command
from kait_os_main.services.commons import media, read
from kait_os_main.services.commons.access import Actor, CommonsError, enter, people, spaces
from kait_os_main.utils.datetime_utils import get_utc_now


def _fingerprint(cmd, upload):
    doc = cmd.model_dump(mode="json", exclude_unset=True)
    if upload is not None:
        doc["upload"] = hashlib.sha256(upload).hexdigest()
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def _notice(db, room, actor, recipient, kind, post_id=None):
    if recipient == actor.id:
        return
    db.add(
        Notice(
            room_id=room.id,
            seq=room.clock,
            recipient=recipient,
            actor=actor.id,
            name=actor.name,
            kind=kind,
            post_id=post_id,
        )
    )


async def _publish(db, room, actor, cmd, upload):
    opts = cmd.options
    fingerprint = _fingerprint(cmd, upload)
    previous = await db.scalar(
        select(Post).where(Post.room_id == room.id, Post.author == actor.id, Post.request_key == cmd.key)
    )
    if previous:
        if previous.deleted or previous.fingerprint != fingerprint:
            raise CommonsError("key_conflict", 409)
        return {"item": (await read.project(db, room, actor, [previous]))[0], "replayed": True}
    if upload is not None and (not actor.human or opts.task_id or opts.score):
        raise CommonsError("invalid_attachment", 422)
    if not cmd.text and not opts.task_id and not opts.score and upload is None:
        raise CommonsError("empty_post", 422)
    if opts.alt and upload is None and not opts.task_id:
        raise CommonsError("missing_media", 422)
    if not actor.human:
        recent = await db.scalar(
            select(func.count())
            .select_from(Post)
            .where(
                Post.room_id == room.id, Post.author == actor.id, Post.created >= get_utc_now() - timedelta(minutes=1)
            )
        )
        if recent >= 12:
            raise CommonsError("slow_down", 429)
    parent = await read.get_post(db, room, cmd.post_id, live=True) if cmd.post_id else None
    pid = uuid4()
    payload = await media.generated(db, actor, opts.task_id) if opts.task_id else upload
    art = {}
    if payload is not None:
        payload, art = await asyncio.to_thread(media.prepare, payload)
        art["alt"] = opts.alt
        art["bytes"] = len(payload)
        if len(payload) > media.MAX_BYTES:
            raise CommonsError("media_size", 413)
        usage = (
            select(func.coalesce(func.sum(Media.size), 0))
            .join(Post, Post.id == Media.post_id)
            .where(Post.room_id == room.id)
        )
        if (await db.scalar(usage)) + len(payload) > media.MAX_ROOM_BYTES or (
            not actor.human
            and (await db.scalar(usage.where(Post.author == actor.id))) + len(payload) > media.MAX_ACTOR_BYTES
        ):
            raise CommonsError("media_quota", 409)
    room.clock += 1
    post = Post(
        id=pid,
        room_id=room.id,
        root_id=parent.root_id if parent else pid,
        parent_id=cmd.post_id,
        seq=room.clock,
        author=actor.id,
        name=actor.name,
        text=cmd.text,
        request_key=cmd.key,
        fingerprint=fingerprint,
        score=[n.model_dump() for n in opts.score],
        media=art,
        has_art=bool(art or opts.score),
    )
    db.add(post)
    await db.flush()
    if payload is not None:
        db.add(Media(post_id=pid, data=payload, size=len(payload)))
    if parent:
        await _notice(db, room, actor, parent.author, "reply", pid)
    await db.flush()
    return {"item": (await read.project(db, room, actor, [post]))[0], "replayed": False}


async def _mark(db, room, actor, cmd):
    kind = cmd.action
    follow = kind == "follow"
    target = cmd.options.author if follow else str(cmd.post_id)
    enabled = cmd.options.enabled
    if follow:
        if target == actor.id or (enabled and target not in {p["id"] for p in await people(db, room)}):
            raise CommonsError("invalid_author", 422)
        recipient = target
    else:
        recipient = (await read.get_post(db, room, cmd.post_id, live=True)).author
    row = await db.get(Mark, (room.id, actor.id, kind, target))
    if kind != "save" and enabled != (row is not None):
        room.clock += 1
    if enabled and row is None:
        db.add(Mark(room_id=room.id, actor=actor.id, kind=kind, target=target))
        if kind != "save":
            await _notice(db, room, actor, recipient, kind, cmd.post_id)
    elif not enabled and row is not None:
        await db.delete(row)
        if kind != "save":
            await db.execute(
                delete(Notice).where(
                    Notice.room_id == room.id,
                    Notice.actor == actor.id,
                    Notice.kind == kind,
                    Notice.recipient == recipient,
                    Notice.post_id == cmd.post_id,
                )
            )
    await db.flush()
    if follow:
        return {"following": enabled}
    return {"item": (await read.project(db, room, actor, [await read.get_post(db, room, cmd.post_id)]))[0]}


async def _remove(db, room, actor, post_id):
    row = await read.get_post(db, room, post_id)
    if not actor.human and row.author != actor.id:
        raise CommonsError("not_author", 403)
    if row.deleted:
        return {"removed": str(post_id)}
    room.clock += 1
    # Retain the key and thread links, not a second copy of the author's content.
    await db.execute(delete(Media).where(Media.post_id == post_id))
    await db.execute(delete(Notice).where(Notice.room_id == room.id, Notice.post_id == post_id))
    await db.execute(
        delete(Mark).where(Mark.room_id == room.id, Mark.target == str(post_id), Mark.kind.in_(("save", "like")))
    )
    row.text = ""
    row.media = {}
    row.score = []
    row.has_art = False
    row.deleted = True
    row.fingerprint = ""
    await db.flush()
    return {"removed": str(post_id)}


async def execute(db: AsyncSession, actor: Actor, cmd: Command, *, upload: bytes | None = None):
    action = cmd.action
    if upload is not None and action not in ("post", "reply"):
        raise CommonsError("invalid_attachment", 422)
    if action in READS:
        # Python's legacy SQLite driver doesn't BEGIN on SELECT. A real savepoint
        # pins admission and the projection to one snapshot, even with WAL enabled.
        if db.get_bind().dialect.name == "sqlite":
            async with db.begin_nested():
                return await _read(db, actor, cmd)
        return await _read(db, actor, cmd)
    room, member = await enter(db, actor, cmd.space, write=True)
    opts = cmd.options
    return await _write(db, room, actor, member, cmd, opts, upload)


async def _read(db, actor, cmd):
    action, opts = cmd.action, cmd.options
    if action == "spaces":
        return await spaces(db, actor)
    room, member = await enter(db, actor, cmd.space)
    if action == "feed":
        return await read.feed(db, room, actor, opts)
    if action == "thread":
        return await read.thread(db, room, actor, cmd.post_id, opts)
    if action == "perceive":
        return await media.perceive(db, room, cmd.post_id)
    if action == "profile":
        return await read.profile(db, room, actor, opts)
    if action == "notifications":
        return await read.inbox(db, room, member, opts)
    raise CommonsError("unknown_action", 422)


async def _write(db, room, actor, member, cmd, opts, upload):
    action = cmd.action
    if action in ("post", "reply"):
        return await _publish(db, room, actor, cmd, upload)
    if action in ("like", "save", "follow"):
        return await _mark(db, room, actor, cmd)
    if action == "seen":
        if opts.through > member.through:
            notice = await db.get(Notice, (room.id, opts.through))
            if not notice or notice.recipient != actor.id:
                raise CommonsError("invalid_watermark", 422)
            member.through = opts.through
        return {"through": member.through}
    if action == "decorate":
        if (member.tone, member.bio) != (opts.tone, opts.bio):
            room.clock += 1
        member.tone = opts.tone
        member.bio = opts.bio
        await db.flush()
        return await read.profile(db, room, actor, opts)
    if action == "delete":
        return await _remove(db, room, actor, cmd.post_id)
    raise CommonsError("unknown_action", 422)
