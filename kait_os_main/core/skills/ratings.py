"""Account-scoped like/dislike verdicts for Skill names.

What this module owns
---------------------
* one row per ``(user_id, name, rater_kind, rater_id)`` in ``skill_ratings``;
* the accumulated per-account counts derived from those rows.

What this module does not own
-----------------------------
Admission, binding, activation, trash, invocation, or any permission decision.
A rating is evaluation evidence only: it never grants or removes access, never
changes admission state, and never trashes a revision. ``lifecycle`` remains the
only owner of those decisions.

Raters
------
``owner_user`` is the account owner acting in Studio. ``ai`` is one executing AI
instance rating a Skill it used. Each rater has its own row, so the owner's vote
and every AI's vote accumulate instead of overwriting one another.

Transaction contract
--------------------
Every function takes an existing ``AsyncSession``, flushes, and returns. It
never commits, rolls back, or closes the caller's transaction. Failures raise
:class:`SkillRatingError`, a ``ValueError`` subclass carrying a fixed ``code``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.db_models.skill_ratings import (
    RATER_KIND_AI,
    RATER_KIND_OWNER,
    RATING_VERDICT_DISLIKE,
    RATING_VERDICT_LIKE,
    SkillRating,
)
from kait_os_main.utils.datetime_utils import get_utc_now

__all__ = [
    "MAX_NOTE_CHARS",
    "MAX_RATING_LIMIT",
    "SkillRatingError",
    "clear_rating",
    "list_ratings",
    "rating_summary",
    "set_rating",
]

MAX_RATING_LIMIT = 100
MAX_NOTE_CHARS = 2000

_VERDICTS = (RATING_VERDICT_LIKE, RATING_VERDICT_DISLIKE)
_RATER_KINDS = (RATER_KIND_OWNER, RATER_KIND_AI)


class SkillRatingError(ValueError):
    """Rating failure carrying a fixed, documented ``code``."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"skill_rating:{code}")


def _fail(code: str) -> None:
    raise SkillRatingError(code)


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


def _verdict(value: Any) -> str:
    candidate = str(value or "").strip().lower()
    if candidate not in _VERDICTS:
        _fail("invalid_verdict")
    return candidate


def _rater_kind(value: Any) -> str:
    candidate = str(value or "").strip().lower()
    if candidate not in _RATER_KINDS:
        _fail("invalid_rater_kind")
    return candidate


def _rater_id(value: Any, kind: str) -> str:
    """Owner ratings carry no id; an AI rating must name its AI instance."""
    text = str(value or "").strip()
    if kind == RATER_KIND_OWNER:
        if text:
            _fail("invalid_rater_id")
        return ""
    if not text:
        _fail("invalid_rater_id")
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        _fail("invalid_rater_id")
        raise  # pragma: no cover


def _revision(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _fail("invalid_revision")
    candidate = value.strip().lower()
    if len(candidate) != 64 or any(ch not in "0123456789abcdef" for ch in candidate):
        _fail("invalid_revision")
    return candidate


def _sanitize(value: Any, limit: int) -> str | None:
    """Strip control characters and cap length. Evidence only, never an instruction."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    cleaned = "".join(ch for ch in text if ch in "\n\t" or (ch >= " " and ch != "\x7f"))
    return cleaned[:limit].strip() or None


def _dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else ""


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _payload(row: SkillRating) -> dict[str, Any]:
    return {
        "name": str(row.name),
        "rater_kind": str(row.rater_kind),
        "rater_id": row.rater_id or None,
        "verdict": str(row.verdict),
        "revision": row.revision,
        "note": row.note,
        "note_is_untrusted_data": True,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


async def _get_row(
    db: AsyncSession,
    user_id: UUID,
    name: str,
    rater_kind: str,
    rater_id: str,
) -> SkillRating | None:
    result = await db.execute(
        select(SkillRating).where(
            SkillRating.user_id == user_id,
            SkillRating.name == name,
            SkillRating.rater_kind == rater_kind,
            SkillRating.rater_id == rater_id,
        )
    )
    return result.scalar_one_or_none()


async def set_rating(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    verdict: str,
    rater_kind: str = RATER_KIND_OWNER,
    rater_id: str | None = None,
    revision: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Record or replace one rater's verdict on one Skill name.

    Idempotent: repeating the same verdict returns the existing row. Changing
    the verdict updates that rater's own row only; other raters keep theirs.
    """
    owner = _owner(user_id)
    canonical = _name(name)
    clean_verdict = _verdict(verdict)
    kind = _rater_kind(rater_kind)
    clean_rater_id = _rater_id(rater_id, kind)
    clean_revision = _revision(revision)
    clean_note = _sanitize(note, MAX_NOTE_CHARS)

    now = get_utc_now()
    existing = await _get_row(db, owner, canonical, kind, clean_rater_id)
    if existing is not None:
        existing.verdict = clean_verdict
        existing.revision = clean_revision if clean_revision is not None else existing.revision
        if clean_note is not None:
            existing.note = clean_note
        existing.updated_at = now
        await db.flush()
        return _payload(existing)

    values = {
        "user_id": owner,
        "name": canonical,
        "rater_kind": kind,
        "rater_id": clean_rater_id,
        "verdict": clean_verdict,
        "revision": clean_revision,
        "note": clean_note,
        "created_at": now,
        "updated_at": now,
    }
    statement = None
    dialect = _dialect_name(db)
    if dialect == "postgresql":
        statement = _pg_insert(SkillRating).values(**values).on_conflict_do_nothing(
            index_elements=["user_id", "name", "rater_kind", "rater_id"]
        )
    elif dialect == "sqlite":
        statement = _sqlite_insert(SkillRating).values(**values).on_conflict_do_nothing(
            index_elements=["user_id", "name", "rater_kind", "rater_id"]
        )
    if statement is not None:
        await db.execute(statement)
        await db.flush()
    else:
        db.add(SkillRating(**values))
        await db.flush()

    stored = await _get_row(db, owner, canonical, kind, clean_rater_id)
    if stored is None:
        _fail("rating_record_conflict")
    return _payload(stored)


async def clear_rating(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    rater_kind: str = RATER_KIND_OWNER,
    rater_id: str | None = None,
) -> dict[str, Any]:
    """Remove one rater's verdict. Removing an absent verdict is not an error."""
    owner = _owner(user_id)
    canonical = _name(name)
    kind = _rater_kind(rater_kind)
    clean_rater_id = _rater_id(rater_id, kind)

    existing = await _get_row(db, owner, canonical, kind, clean_rater_id)
    if existing is None:
        return {"name": canonical, "rater_kind": kind, "rater_id": clean_rater_id or None,
                "verdict": None, "removed": False}
    await db.delete(existing)
    await db.flush()
    return {"name": canonical, "rater_kind": kind, "rater_id": clean_rater_id or None,
            "verdict": None, "removed": True}


async def list_ratings(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List rating rows for the account, newest first, optionally scoped to one name."""
    owner = _owner(user_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RATING_LIMIT:
        _fail("invalid_limit")
    query = select(SkillRating).where(SkillRating.user_id == owner)
    if name is not None:
        query = query.where(SkillRating.name == _name(name))
    query = query.order_by(SkillRating.updated_at.desc()).limit(limit)
    result = await db.execute(query)
    return [_payload(row) for row in result.scalars().all()]


async def rating_summary(
    db: AsyncSession,
    user_id: UUID,
    *,
    names: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Accumulated like/dislike counts per Skill name for this account.

    Counts are per account and include every rater, so the owner's verdict and
    each AI instance's verdict add up. Names with no ratings are omitted.
    """
    owner = _owner(user_id)
    query = select(SkillRating).where(SkillRating.user_id == owner)
    if names is not None:
        canonical = [_name(item) for item in names]
        if not canonical:
            return {}
        query = query.where(SkillRating.name.in_(canonical))
    result = await db.execute(query)

    summary: dict[str, dict[str, Any]] = {}
    for row in result.scalars().all():
        bucket = summary.setdefault(str(row.name), {
            "name": str(row.name),
            "like": 0,
            "dislike": 0,
            "owner_verdict": None,
            "ai_verdicts": [],
        })
        if row.verdict == RATING_VERDICT_LIKE:
            bucket["like"] += 1
        elif row.verdict == RATING_VERDICT_DISLIKE:
            bucket["dislike"] += 1
        if row.rater_kind == RATER_KIND_OWNER:
            bucket["owner_verdict"] = str(row.verdict)
        else:
            bucket["ai_verdicts"].append({
                "rater_id": row.rater_id or None,
                "verdict": str(row.verdict),
                "updated_at": _iso(row.updated_at),
            })
    return summary
