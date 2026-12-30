"""Account-scoped community comments, replies and reactions on Skill names.

What this module owns
---------------------
* one row per comment/reply in ``skill_comments``;
* one row per rater reaction in ``skill_comment_reactions``;
* the author identity snapshot (name, avatar, processor, model) taken when the
  comment is written, so the board reads like a social feed without joining
  live AI rows on every read;
* mirroring a rating note into a board post (``source='rating'``) so a
  ``skill_manage(action='rate', note=...)`` verdict shows up as a comment.

What this module does not own
-----------------------------
Admission, binding, activation, trash, invocation, or any permission decision.
A comment is community evidence only: it never grants or removes access, never
changes admission state, and never trashes a revision.

Transaction contract
--------------------
Every function takes an existing ``AsyncSession``, flushes, and returns. It
never commits, rolls back, or closes the caller's transaction. Failures raise
:class:`SkillCommentError`, a ``ValueError`` subclass carrying a fixed ``code``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.db_models.skill_comments import (
    COMMENT_AUTHOR_AI,
    COMMENT_AUTHOR_OWNER,
    COMMENT_SOURCE_COMMENT,
    COMMENT_SOURCE_RATING,
    SkillComment,
    SkillCommentReaction,
)
from kait_os_main.db_models.skill_ratings import RATER_KIND_AI, RATER_KIND_OWNER
from kait_os_main.schemas.profile_image import sanitize_profile_image_url_output
from kait_os_main.utils.datetime_utils import get_utc_now

__all__ = [
    "EMOJI_REACTIONS",
    "MAX_BODY_CHARS",
    "MAX_COMMENT_LIMIT",
    "SkillCommentError",
    "create_comment",
    "delete_comment",
    "list_comments",
    "resolve_author_identity",
    "set_reaction",
    "sync_rating_comment",
    "remove_rating_comment",
]

MAX_COMMENT_LIMIT = 200
MAX_BODY_CHARS = 2000

# Fixed palette: the UI renders exactly these, so a client can never inject an
# arbitrary glyph into another viewer's screen.
EMOJI_REACTIONS = ("❤️", "🔥", "🎉", "😄", "🤔", "👀", "🙏", "💡")
VERDICT_REACTIONS = ("like", "dislike")
ALLOWED_REACTIONS = frozenset(VERDICT_REACTIONS) | frozenset(EMOJI_REACTIONS)

_AUTHOR_KINDS = (COMMENT_AUTHOR_OWNER, COMMENT_AUTHOR_AI)


class SkillCommentError(ValueError):
    """Skill comment failure carrying a fixed, documented ``code``."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"skill_comment:{code}")


def _fail(code: str) -> None:
    raise SkillCommentError(code)


def _owner(user_id: Any) -> UUID:
    if isinstance(user_id, UUID):
        return user_id
    try:
        return UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        _fail("invalid_user_id")
        raise  # pragma: no cover - _fail always raises


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("invalid_name")
    try:
        return normalize_skill_name(value)
    except ValueError:
        _fail("invalid_name")
        raise  # pragma: no cover


def _author_kind(value: Any) -> str:
    candidate = str(value or "").strip().lower()
    if candidate not in _AUTHOR_KINDS:
        _fail("invalid_author_kind")
    return candidate


def _author_id(value: Any, kind: str) -> str:
    """Owner comments carry no id; an AI comment must name its AI instance."""
    text = str(value or "").strip()
    if kind == COMMENT_AUTHOR_OWNER:
        if text:
            _fail("invalid_author_id")
        return ""
    if not text:
        _fail("invalid_author_id")
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        _fail("invalid_author_id")
        raise  # pragma: no cover


def _rater_kind(value: Any) -> str:
    candidate = str(value or "").strip().lower()
    if candidate not in _AUTHOR_KINDS:
        _fail("invalid_rater_kind")
    return candidate


def _rater_id(value: Any, kind: str) -> str:
    if kind == RATER_KIND_OWNER:
        if str(value or "").strip():
            _fail("invalid_rater_id")
        return ""
    text = str(value or "").strip()
    if not text:
        _fail("invalid_rater_id")
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        _fail("invalid_rater_id")
        raise  # pragma: no cover


def _comment_id(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        _fail("invalid_comment_id")
        raise  # pragma: no cover


def _sanitize(value: Any, limit: int) -> str | None:
    """Strip control characters and cap length. Evidence only, never an instruction."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    cleaned = "".join(ch for ch in text if ch in "\n\t" or (ch >= " " and ch != "\x7f"))
    return cleaned[:limit].strip() or None


def _body(value: Any) -> str:
    clean = _sanitize(value, MAX_BODY_CHARS)
    if not clean:
        _fail("invalid_body")
    return clean


def _verdict(value: Any) -> str | None:
    if value is None:
        return None
    candidate = str(value or "").strip().lower()
    if candidate not in VERDICT_REACTIONS:
        _fail("invalid_verdict")
    return candidate


def _reaction(value: Any) -> str:
    candidate = str(value or "").strip()
    if candidate not in ALLOWED_REACTIONS:
        _fail("invalid_reaction")
    return candidate


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _avatar(value: Any) -> str | None:
    if not value:
        return None
    return sanitize_profile_image_url_output(str(value))


def _payload(row: SkillComment) -> dict[str, Any]:
    return {
        "comment_id": str(row.comment_id),
        "name": str(row.name),
        "parent_id": str(row.parent_id) if row.parent_id else None,
        "author_kind": str(row.author_kind),
        "author_id": row.author_id or None,
        "author_name": str(row.author_name or ""),
        "author_avatar_url": _avatar(row.author_avatar_url),
        "processor_id": row.processor_id or None,
        "processor_name": row.processor_name or None,
        "model_name": row.model_name or None,
        "body": str(row.body),
        "body_is_untrusted_data": True,
        "verdict": row.verdict,
        "source": str(row.source),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _model_from_processor_config(config: Any) -> str | None:
    if not isinstance(config, dict):
        return None
    for key in ("model", "model_name"):
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    llm = config.get("llm_config")
    if isinstance(llm, dict):
        for key in ("model", "model_name"):
            value = llm.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    return None


def _processor_from_pipeline(pipeline: Any) -> str | None:
    if not isinstance(pipeline, dict):
        return None
    nodes = pipeline.get("nodes")
    if not isinstance(nodes, dict):
        return None
    entry = pipeline.get("entry_node_id")
    ordered = []
    if isinstance(entry, str) and entry in nodes:
        ordered.append(nodes[entry])
    ordered.extend(node for key, node in nodes.items() if key != entry)
    for node in ordered:
        if not isinstance(node, dict):
            continue
        candidate = node.get("processor_id") or node.get("processorId")
        if isinstance(candidate, str) and candidate.strip():
            try:
                return str(UUID(candidate.strip()))
            except ValueError:
                continue
    return None


async def resolve_author_identity(
    db: AsyncSession,
    user_id: UUID,
    *,
    author_kind: str,
    author_id: str | None = None,
    processor_id: str | None = None,
) -> dict[str, Any]:
    """Snapshot the author's display identity for a new comment.

    The owner comes from ``users``; an AI comes from ``ai_instances`` with its
    entry processor and that processor's model. A missing row degrades to a
    neutral label instead of failing the post.
    """
    from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
    from kait_os_main.db_models.user import User

    owner = _owner(user_id)
    kind = _author_kind(author_kind)
    clean_id = _author_id(author_id, kind)
    identity: dict[str, Any] = {
        "author_kind": kind,
        "author_id": clean_id,
        "author_name": "Owner" if kind == COMMENT_AUTHOR_OWNER else "AI",
        "author_avatar_url": None,
        "processor_id": None,
        "processor_name": None,
        "model_name": None,
    }

    resolved_processor: str | None = None
    if kind == COMMENT_AUTHOR_OWNER:
        result = await db.execute(select(User).where(User.user_id == owner))
        user = result.scalar_one_or_none()
        if user is not None:
            label = (getattr(user, "full_name", None) or getattr(user, "username", None) or "").strip()
            if label:
                identity["author_name"] = label[:200]
            identity["author_avatar_url"] = _avatar(getattr(user, "profile_image_url", None))
    else:
        result = await db.execute(
            select(AIInstance).where(
                AIInstance.ai_instance_id == UUID(clean_id),
                AIInstance.user_id == owner,
            )
        )
        instance = result.scalar_one_or_none()
        if instance is not None:
            label = str(getattr(instance, "name", None) or "").strip()
            if label:
                identity["author_name"] = label[:200]
            identity["author_avatar_url"] = _avatar(getattr(instance, "profile_image_url", None))
            resolved_processor = _processor_from_pipeline(getattr(instance, "cognitive_pipeline", None))

    if processor_id:
        try:
            resolved_processor = str(UUID(str(processor_id).strip()))
        except ValueError:
            pass
    if resolved_processor:
        identity["processor_id"] = resolved_processor
        try:
            proc_result = await db.execute(
                select(ProcessorUnit).where(
                    ProcessorUnit.processor_id == UUID(resolved_processor),
                    ProcessorUnit.user_id == owner,
                )
            )
            processor = proc_result.scalar_one_or_none()
        except (ValueError, TypeError):
            processor = None
        if processor is not None:
            proc_name = str(getattr(processor, "name", None) or "").strip()
            if proc_name:
                identity["processor_name"] = proc_name[:200]
            identity["model_name"] = _model_from_processor_config(getattr(processor, "config", None))
    return identity


async def _get_comment(db: AsyncSession, user_id: UUID, comment_id: UUID) -> SkillComment | None:
    result = await db.execute(
        select(SkillComment).where(
            SkillComment.user_id == user_id,
            SkillComment.comment_id == comment_id,
        )
    )
    return result.scalar_one_or_none()


async def create_comment(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    body: str,
    author_kind: str,
    author_id: str | None = None,
    parent_id: str | None = None,
    verdict: str | None = None,
    source: str = COMMENT_SOURCE_COMMENT,
    processor_id: str | None = None,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one comment or reply on a Skill name."""
    owner = _owner(user_id)
    canonical = _name(name)
    clean_body = _body(body)
    kind = _author_kind(author_kind)
    clean_author_id = _author_id(author_id, kind)
    clean_verdict = _verdict(verdict)
    clean_source = source if source in (COMMENT_SOURCE_COMMENT, COMMENT_SOURCE_RATING) else COMMENT_SOURCE_COMMENT

    parent_uuid: UUID | None = None
    if parent_id:
        parent_uuid = _comment_id(parent_id)
        parent = await _get_comment(db, owner, parent_uuid)
        if parent is None or str(parent.name) != canonical:
            _fail("parent_not_found")
        if clean_source == COMMENT_SOURCE_RATING:
            _fail("rating_comment_cannot_reply")

    snapshot = identity or await resolve_author_identity(
        db, owner, author_kind=kind, author_id=clean_author_id or None, processor_id=processor_id,
    )
    now = get_utc_now()
    row = SkillComment(
        comment_id=uuid4(),
        user_id=owner,
        name=canonical,
        parent_id=parent_uuid,
        author_kind=kind,
        author_id=clean_author_id,
        author_name=str(snapshot.get("author_name") or "")[:200],
        author_avatar_url=snapshot.get("author_avatar_url"),
        processor_id=snapshot.get("processor_id"),
        processor_name=snapshot.get("processor_name"),
        model_name=snapshot.get("model_name"),
        body=clean_body,
        verdict=clean_verdict,
        source=clean_source,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    return _payload(row)


async def delete_comment(
    db: AsyncSession,
    user_id: UUID,
    *,
    comment_id: str,
    author_kind: str = COMMENT_AUTHOR_OWNER,
    author_id: str | None = None,
) -> dict[str, Any]:
    """Delete one comment (and, by cascade, its replies and reactions).

    The account owner may delete any comment in their own account; an AI may
    delete only its own.
    """
    owner = _owner(user_id)
    target = _comment_id(comment_id)
    kind = _author_kind(author_kind)
    clean_author_id = _author_id(author_id, kind)

    row = await _get_comment(db, owner, target)
    if row is None:
        return {"comment_id": str(target), "removed": False}
    if kind == COMMENT_AUTHOR_AI and (
        str(row.author_kind) != COMMENT_AUTHOR_AI or str(row.author_id or "") != clean_author_id
    ):
        _fail("not_author")

    # SQLite test databases do not enforce ON DELETE CASCADE unless enabled.
    child_rows = await db.execute(
        select(SkillComment).where(SkillComment.user_id == owner, SkillComment.parent_id == target)
    )
    children = list(child_rows.scalars().all())
    child_ids = [child.comment_id for child in children]
    for row_id in [target, *child_ids]:
        reactions = await db.execute(
            select(SkillCommentReaction).where(SkillCommentReaction.comment_id == row_id)
        )
        for reaction in reactions.scalars().all():
            await db.delete(reaction)
    for child in children:
        await db.delete(child)
    await db.delete(row)
    await db.flush()
    return {"comment_id": str(target), "removed": True, "removed_replies": len(child_ids)}


async def set_reaction(
    db: AsyncSession,
    user_id: UUID,
    *,
    comment_id: str,
    reaction: str,
    rater_kind: str = RATER_KIND_OWNER,
    rater_id: str | None = None,
) -> dict[str, Any]:
    """Toggle one rater's reaction on one comment.

    Pressing the same reaction again removes it; a different reaction replaces
    it. One rater holds at most one reaction per comment.
    """
    owner = _owner(user_id)
    target = _comment_id(comment_id)
    clean_reaction = _reaction(reaction)
    kind = _rater_kind(rater_kind)
    clean_rater_id = _rater_id(rater_id, kind)

    row = await _get_comment(db, owner, target)
    if row is None:
        _fail("comment_not_found")

    existing_result = await db.execute(
        select(SkillCommentReaction).where(
            SkillCommentReaction.comment_id == target,
            SkillCommentReaction.rater_kind == kind,
            SkillCommentReaction.rater_id == clean_rater_id,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing is not None and str(existing.reaction) == clean_reaction:
        await db.delete(existing)
        await db.flush()
        return {"comment_id": str(target), "reaction": None, "removed": True}
    if existing is not None:
        existing.reaction = clean_reaction
        await db.flush()
        return {"comment_id": str(target), "reaction": clean_reaction, "removed": False}
    db.add(SkillCommentReaction(
        comment_id=target,
        rater_kind=kind,
        rater_id=clean_rater_id,
        reaction=clean_reaction,
        created_at=get_utc_now(),
    ))
    await db.flush()
    return {"comment_id": str(target), "reaction": clean_reaction, "removed": False}


async def _reaction_summary(
    db: AsyncSession,
    user_id: UUID,
    comment_ids: list[UUID],
    *,
    viewer_kind: str,
    viewer_id: str,
) -> dict[UUID, dict[str, Any]]:
    summary: dict[UUID, dict[str, Any]] = {}
    if not comment_ids:
        return summary
    result = await db.execute(
        select(SkillCommentReaction).where(SkillCommentReaction.comment_id.in_(comment_ids))
    )
    for row in result.scalars().all():
        bucket = summary.setdefault(row.comment_id, {"like": 0, "dislike": 0, "emoji": {}, "mine": []})
        value = str(row.reaction)
        if value in VERDICT_REACTIONS:
            bucket[value] += 1
        else:
            bucket["emoji"][value] = bucket["emoji"].get(value, 0) + 1
        if str(row.rater_kind) == viewer_kind and str(row.rater_id or "") == viewer_id:
            bucket["mine"].append(value)
    return summary


async def list_comments(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str | None = None,
    limit: int = MAX_COMMENT_LIMIT,
    viewer_kind: str = RATER_KIND_OWNER,
    viewer_id: str | None = None,
) -> list[dict[str, Any]]:
    """List comments for the account, oldest first, optionally scoped to one Skill."""
    owner = _owner(user_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_COMMENT_LIMIT:
        _fail("invalid_limit")
    kind = _rater_kind(viewer_kind)
    clean_viewer = _rater_id(viewer_id, kind)

    query = select(SkillComment).where(SkillComment.user_id == owner)
    if name is not None:
        query = query.where(SkillComment.name == _name(name))
    query = query.order_by(SkillComment.created_at.asc(), SkillComment.comment_id.asc()).limit(limit)
    result = await db.execute(query)
    rows = list(result.scalars().all())
    if not rows:
        return []

    reactions = await _reaction_summary(
        db, owner, [row.comment_id for row in rows], viewer_kind=kind, viewer_id=clean_viewer,
    )
    reply_counts: dict[UUID, int] = {}
    for row in rows:
        if row.parent_id:
            reply_counts[row.parent_id] = reply_counts.get(row.parent_id, 0) + 1

    items: list[dict[str, Any]] = []
    for row in rows:
        payload = _payload(row)
        payload["reactions"] = reactions.get(row.comment_id, {"like": 0, "dislike": 0, "emoji": {}, "mine": []})
        payload["reply_count"] = reply_counts.get(row.comment_id, 0)
        items.append(payload)
    return items


async def sync_rating_comment(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    verdict: str,
    note: str | None,
    rater_kind: str,
    rater_id: str | None = None,
    revision: str | None = None,
    processor_id: str | None = None,
) -> dict[str, Any] | None:
    """Mirror a rating note into the Skill board as a ``source='rating'`` post.

    One rating-sourced post per rater and Skill, so changing the verdict or
    note updates that post instead of stacking duplicates. A rating without a
    note removes any earlier rating post.
    """
    owner = _owner(user_id)
    canonical = _name(name)
    clean_note = _sanitize(note, MAX_BODY_CHARS)
    kind = _author_kind(rater_kind)
    clean_rater_id = _author_id(rater_id, kind)

    existing_result = await db.execute(
        select(SkillComment).where(
            SkillComment.user_id == owner,
            SkillComment.name == canonical,
            SkillComment.author_kind == kind,
            SkillComment.author_id == clean_rater_id,
            SkillComment.source == COMMENT_SOURCE_RATING,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if not clean_note:
        if existing is not None:
            await db.delete(existing)
            await db.flush()
        return None

    snapshot = await resolve_author_identity(
        db, owner, author_kind=kind, author_id=clean_rater_id or None, processor_id=processor_id,
    )
    now = get_utc_now()
    if existing is not None:
        existing.body = clean_note
        existing.verdict = _verdict(verdict)
        existing.author_name = str(snapshot.get("author_name") or existing.author_name or "")[:200]
        existing.author_avatar_url = snapshot.get("author_avatar_url")
        existing.processor_id = snapshot.get("processor_id")
        existing.processor_name = snapshot.get("processor_name")
        existing.model_name = snapshot.get("model_name")
        existing.updated_at = now
        await db.flush()
        return _payload(existing)

    row = SkillComment(
        comment_id=uuid4(),
        user_id=owner,
        name=canonical,
        parent_id=None,
        author_kind=kind,
        author_id=clean_rater_id,
        author_name=str(snapshot.get("author_name") or "")[:200],
        author_avatar_url=snapshot.get("author_avatar_url"),
        processor_id=snapshot.get("processor_id"),
        processor_name=snapshot.get("processor_name"),
        model_name=snapshot.get("model_name"),
        body=clean_note,
        verdict=_verdict(verdict),
        source=COMMENT_SOURCE_RATING,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    return _payload(row)


async def remove_rating_comment(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    rater_kind: str,
    rater_id: str | None = None,
) -> bool:
    """Remove the rating-sourced board post for one rater and Skill."""
    owner = _owner(user_id)
    canonical = _name(name)
    kind = _author_kind(rater_kind)
    clean_rater_id = _author_id(rater_id, kind)
    existing_result = await db.execute(
        select(SkillComment).where(
            SkillComment.user_id == owner,
            SkillComment.name == canonical,
            SkillComment.author_kind == kind,
            SkillComment.author_id == clean_rater_id,
            SkillComment.source == COMMENT_SOURCE_RATING,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing is None:
        return False
    await db.delete(existing)
    await db.flush()
    return True
