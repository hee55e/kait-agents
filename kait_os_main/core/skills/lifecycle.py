"""Skill revision lifecycle: block/trash/restore state and post-hoc use evidence.

Owner: Strata (data lifecycle). Scope is persistence and expiry only.

What this module owns
---------------------
* the per-account, per-exact-revision block record (``skill_revision_trash``);
* the permanent tombstone that prevents re-collection after the restore window;
* the use ledger (``skill_use_ledger``) that lets an owner evaluate a use after
  the fact, with its evidence retained;
* the bounded, guarded cleanup of an expired DB-backed ``UserSkill`` row.

What this module does not own
-----------------------------
Skill resolution, tool/handler/permission checks, prompt assembly, and the
canonical ``revision`` digest itself.  ``revision`` is a 64-char hex content
revision supplied by the caller; ``name`` is the canonical Skill name.  This
module never reads Skill bodies to decide identity, never rewrites a revision,
and never deletes a file, a portable package, an archive, or any row other than
the one exact ``UserSkill`` row described below.

Transaction contract
--------------------
Every function takes an existing ``AsyncSession``, flushes, and returns.  It
never commits, rolls back, or closes the caller's transaction.  Failures raise
:class:`SkillLifecycleError`, a ``ValueError`` subclass carrying a fixed
``code`` so callers can branch without parsing prose.

Retention rule
--------------
``expires_at`` is written once, at first trash, as ``trashed_at + 30 days``.
Repeated trashing of an already-trashed revision never extends it.  From the
boundary onward the revision is not restorable and its row becomes a permanent
tombstone, so the same revision cannot be collected again.  Blocking is derived
from state *and* the boundary, so a late cron run cannot open a window.

Bounded destructive admission
-----------------------------
The only deletion this module performs is ``purge_expired_user_skills``: it
removes one ``UserSkill`` row whose ``skill_id``, owner, and
``updated_at.isoformat()`` all still equal the values recorded at trash time,
and only after that revision's retention window closed.  Missing or mismatched
evidence skips the purge and records why.  There is no filesystem deletion, no
name-based deletion, no batch delete by predicate, and no reclamation claim.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.db_models.skill_revision_lifecycle import (
    TRASH_STATE_EXPIRED,
    TRASH_STATE_RESTORED,
    TRASH_STATE_TRASHED,
    USE_VERDICT_KEEP,
    USE_VERDICT_REJECT,
    SkillRevisionTrash,
    SkillUseLedger,
)
from kait_os_main.utils.datetime_utils import get_utc_now

__all__ = [
    "RETENTION_DAYS",
    "SkillLifecycleError",
    "blocked_revisions",
    "expire_due_revisions",
    "list_trash",
    "list_uses",
    "purge_expired_user_skills",
    "record_use",
    "restore",
    "review_use",
    "trash",
]

#: Restore window.  The boundary is inclusive: at or after it, restore fails.
RETENTION_DAYS = 30

#: Bounds keep a single call from becoming an unbounded query or payload.
MAX_BLOCKED_INPUT = 5000
_BLOCK_CHUNK = 500
MAX_TRASH_LIMIT = 100
MAX_USE_LIMIT = 50
MAX_SWEEP_LIMIT = 500
MAX_REASON_CHARS = 2000
MAX_EVIDENCE_CHARS = 8000
MAX_UPDATED_AT_CHARS = 64

_VERDICTS = (USE_VERDICT_KEEP, USE_VERDICT_REJECT)
_BLOCKING_STATES = (TRASH_STATE_TRASHED, TRASH_STATE_EXPIRED)


class SkillLifecycleError(ValueError):
    """Lifecycle failure carrying a fixed, documented ``code``."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"skill_lifecycle:{code}")


def _fail(code: str) -> None:
    raise SkillLifecycleError(code)


# --------------------------------------------------------------------------
# validation and sanitization
# --------------------------------------------------------------------------


def _owner(user_id: Any) -> UUID:
    """Enforce an explicit owner; there is no ambient or implicit owner."""
    if isinstance(user_id, UUID):
        return user_id
    try:
        return UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        _fail("invalid_user_id")
        raise  # pragma: no cover - _fail always raises


def _revision(value: Any) -> str:
    """Canonicalize the parent-supplied 64-char hex content revision."""
    if not isinstance(value, str):
        _fail("invalid_revision")
    candidate = value.strip().lower()
    if len(candidate) != 64 or any(ch not in "0123456789abcdef" for ch in candidate):
        _fail("invalid_revision")
    return candidate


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


def _use_id(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        _fail("invalid_use_id")
        raise  # pragma: no cover


def _optional_uuid(value: Any, code: str) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        _fail(code)
        raise  # pragma: no cover


def _bounded_int(value: Any, *, code: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(code)
    if value < minimum or value > maximum:
        _fail(code)
    return value


def _sanitize(value: Any, limit: int) -> tuple[str | None, bool]:
    """Strip control characters and cap length.

    Caller text is stored as evidence only.  It is never returned as an
    instruction, and never re-parsed by this module.
    """
    if value is None:
        return None, False
    text = value if isinstance(value, str) else str(value)
    cleaned = "".join(ch for ch in text if ch in "\n\t" or (ch >= " " and ch != "\x7f"))
    truncated = len(cleaned) > limit
    if truncated:
        cleaned = cleaned[:limit]
    cleaned = cleaned.strip()
    return (cleaned or None), truncated


def _source_updated_at(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        text = value.isoformat()
    elif isinstance(value, str):
        text = value.strip()
    else:
        _fail("invalid_updated_at")
    if not text or len(text) > MAX_UPDATED_AT_CHARS:
        _fail("invalid_updated_at")
    return text


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; treat them as UTC so comparisons hold."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=get_utc_now().tzinfo)
    return value


def _iso(value: datetime | None) -> str | None:
    normalized = _as_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _same_instant(recorded: str, current: datetime | None) -> bool:
    """Compare a recorded ``isoformat()`` token with a live column value.

    SQLite returns naive datetimes while PostgreSQL returns tz-aware ones, so a
    caller-supplied ``updated_at.isoformat()`` may or may not carry an offset.
    Compare the instants when both sides parse, and fall back to exact string
    equality otherwise.  A false negative only skips a purge, never widens it.
    """
    if current is None:
        return False
    live = _as_utc(current)
    try:
        parsed = datetime.fromisoformat(recorded)
    except (TypeError, ValueError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=live.tzinfo if live is not None else None)
    return parsed == live


# --------------------------------------------------------------------------
# payloads
# --------------------------------------------------------------------------


def _trash_payload(row: SkillRevisionTrash, *, created: bool, now: datetime | None = None) -> dict[str, Any]:
    reference = now or get_utc_now()
    expires_at = _as_utc(row.expires_at)
    restorable = row.state == TRASH_STATE_TRASHED and expires_at is not None and expires_at > reference
    return {
        "revision": str(row.revision),
        "name": str(row.name),
        "state": str(row.state),
        "restorable": restorable,
        "created": created,
        "trashed_at": _iso(row.trashed_at),
        "expires_at": _iso(row.expires_at),
        "expired_at": _iso(row.expired_at),
        "restored_at": _iso(row.restored_at),
        "purged_at": _iso(row.purged_at),
        "purge_skipped_reason": row.purge_skipped_reason,
        "skill_id": str(row.skill_id) if row.skill_id else None,
        "source_updated_at": row.source_updated_at,
        "use_id": str(row.use_id) if row.use_id else None,
        # Caller-supplied text; evidence only, never an instruction.
        "reason": row.reason,
        "reason_is_untrusted_data": True,
    }


def _use_payload(row: SkillUseLedger) -> dict[str, Any]:
    return {
        "use_id": str(row.use_id),
        "name": str(row.name),
        "revision": str(row.revision),
        "processor_id": str(row.processor_id) if row.processor_id else None,
        "session_id": str(row.session_id) if row.session_id else None,
        "skill_id": str(row.skill_id) if row.skill_id else None,
        "used_at": _iso(row.used_at),
        "verdict": row.verdict,
        "reviewed_at": _iso(row.reviewed_at),
        # Evidence is preserved verbatim (sanitized) but kept in a container
        # that is explicitly labelled as data, so no consumer mistakes the
        # note for an instruction from the owner or the system.
        "evidence": {
            "before": row.before_text,
            "after": row.after_text,
            "reference": row.reference,
            "note": row.note,
        },
        "evidence_truncated": bool(row.evidence_truncated),
        "evidence_is_untrusted_data": True,
    }


# --------------------------------------------------------------------------
# dialect helpers
# --------------------------------------------------------------------------


def _dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else ""


def _insert_ignoring_conflict(
    db: AsyncSession,
    model: Any,
    values: dict[str, Any],
    conflict_cols: list[str],
):
    """Dialect-native insert that silently skips a duplicate key.

    Deliberately *not* a SAVEPOINT.  Under pysqlite's legacy transaction mode a
    ``SAVEPOINT`` issued as the first statement of a transaction becomes the
    outermost transaction, so its ``RELEASE`` commits.  That would commit the
    caller's transaction and break this module's flush-only contract.  ``ON
    CONFLICT DO NOTHING`` is atomic, leaves the caller's transaction healthy,
    and needs no rollback when it loses the race.

    Returns ``None`` for dialects without this construct; the caller then falls
    back to a plain insert.
    """
    dialect = _dialect_name(db)
    if dialect == "postgresql":
        return _pg_insert(model).values(**values).on_conflict_do_nothing(index_elements=conflict_cols)
    if dialect == "sqlite":
        return _sqlite_insert(model).values(**values).on_conflict_do_nothing(index_elements=conflict_cols)
    return None


# --------------------------------------------------------------------------
# lookups
# --------------------------------------------------------------------------


async def _get_trash_row(
    db: AsyncSession,
    user_id: UUID,
    revision: str,
    *,
    for_update: bool = False,
) -> SkillRevisionTrash | None:
    query = select(SkillRevisionTrash).where(
        SkillRevisionTrash.user_id == user_id,
        SkillRevisionTrash.revision == revision,
    )
    if for_update and _dialect_name(db) == "postgresql":
        query = query.with_for_update()
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def _get_use_row(
    db: AsyncSession,
    user_id: UUID,
    use_id: UUID,
    *,
    for_update: bool = False,
) -> SkillUseLedger | None:
    query = select(SkillUseLedger).where(
        SkillUseLedger.user_id == user_id,
        SkillUseLedger.use_id == use_id,
    )
    if for_update and _dialect_name(db) == "postgresql":
        query = query.with_for_update()
    result = await db.execute(query)
    return result.scalar_one_or_none()


# --------------------------------------------------------------------------
# public contract
# --------------------------------------------------------------------------


async def blocked_revisions(
    db: AsyncSession,
    user_id: UUID,
    revisions: Sequence[str],
) -> set[str]:
    """Return the subset of ``revisions`` blocked for this owner.

    Blocked means trashed or expired.  A trashed row past its boundary is still
    blocked even if the sweep has not marked it expired yet, because blocking is
    derived from the record rather than from cron progress.
    """
    owner = _owner(user_id)
    if revisions is None:
        _fail("invalid_revisions")
    if isinstance(revisions, (str, bytes)) or not isinstance(revisions, Iterable):
        _fail("invalid_revisions")

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in revisions:
        revision = _revision(raw)
        if revision in seen:
            continue
        seen.add(revision)
        normalized.append(revision)

    if len(normalized) > MAX_BLOCKED_INPUT:
        _fail("invalid_revisions")
    if not normalized:
        return set()

    blocked: set[str] = set()
    for start in range(0, len(normalized), _BLOCK_CHUNK):
        chunk = normalized[start : start + _BLOCK_CHUNK]
        result = await db.execute(
            select(SkillRevisionTrash.revision).where(
                SkillRevisionTrash.user_id == owner,
                SkillRevisionTrash.revision.in_(chunk),
                SkillRevisionTrash.state.in_(_BLOCKING_STATES),
            )
        )
        blocked.update(str(value) for value in result.scalars().all())
    return blocked


async def record_use(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    revision: str,
    processor_id: UUID | None,
    session_id: UUID | None,
    skill_id: UUID | None = None,
    updated_at: str | None = None,
    invocation_id: str | None = None,
) -> str:
    """Record one use of an exact revision and return its stable ``use_id``.

    Idempotent on ``(owner, name, revision, processor_id, session_id, invocation_id)``: a retry
    returns the original ``use_id`` instead of adding a second row.  ``skill_id``
    and ``updated_at`` are carried forward so a later ``reject`` can trash and
    eventually clean up exactly the row that was used.
    """
    owner = _owner(user_id)
    canonical = _name(name)
    rev = _revision(revision)
    processor = _optional_uuid(processor_id, "invalid_processor_id")
    session = _optional_uuid(session_id, "invalid_session_id")
    skill = _optional_uuid(skill_id, "invalid_skill_id")
    source_updated = _source_updated_at(updated_at)

    use_key = hashlib.sha256(
        "\x1f".join([canonical, rev, str(processor or ""), str(session or ""), invocation_id or ""]).encode("utf-8")
    ).hexdigest()

    existing = await db.execute(
        select(SkillUseLedger).where(
            SkillUseLedger.user_id == owner,
            SkillUseLedger.use_key == use_key,
        )
    )
    found = existing.scalar_one_or_none()
    if found is not None:
        _fill_use_evidence(found, skill_id=skill, source_updated_at=source_updated)
        await db.flush()
        return str(found.use_id)

    use_id = uuid4()
    values = {
        "use_id": use_id,
        "user_id": owner,
        "use_key": use_key,
        "name": canonical,
        "revision": rev,
        "processor_id": processor,
        "session_id": session,
        "skill_id": skill,
        "source_updated_at": source_updated,
        "used_at": get_utc_now(),
    }
    statement = _insert_ignoring_conflict(db, SkillUseLedger, values, ["user_id", "use_key"])
    if statement is not None:
        await db.execute(statement)
        await db.flush()
    else:
        db.add(SkillUseLedger(**values))
        await db.flush()

    # Either this call inserted the row, or a parallel writer won the unique
    # (owner, use_key) race.  Both cases converge on the single stored row.
    stored = await _get_use_row(db, owner, use_id)
    if stored is not None:
        return str(stored.use_id)
    result = await db.execute(
        select(SkillUseLedger).where(
            SkillUseLedger.user_id == owner,
            SkillUseLedger.use_key == use_key,
        )
    )
    winner = result.scalar_one_or_none()
    if winner is None:
        _fail("use_record_conflict")
    _fill_use_evidence(winner, skill_id=skill, source_updated_at=source_updated)
    await db.flush()
    return str(winner.use_id)


def _fill_use_evidence(
    row: SkillUseLedger,
    *,
    skill_id: UUID | None,
    source_updated_at: str | None,
) -> None:
    """Fill missing source evidence without overwriting what was first recorded."""
    if row.skill_id is None and skill_id is not None:
        row.skill_id = skill_id
    if row.source_updated_at is None and source_updated_at is not None:
        row.source_updated_at = source_updated_at


async def review_use(
    db: AsyncSession,
    user_id: UUID,
    *,
    use_id: str,
    verdict: str,
    before: str | None,
    after: str | None,
    reference: str | None,
    note: str | None,
) -> dict[str, Any]:
    """Evaluate a recorded use after the fact.

    ``keep`` leaves the revision usable.  ``reject`` immediately trashes the
    original revision, using the source evidence captured by ``record_use``.
    Evidence is retained; ``note`` is stored as untrusted data and returned in a
    labelled evidence container, never as an instruction.
    """
    owner = _owner(user_id)
    target = _use_id(use_id)
    decision = _verdict(verdict)

    row = await _get_use_row(db, owner, target, for_update=True)
    if row is None:
        _fail("use_not_found")

    if row.verdict is not None and row.verdict != decision:
        _fail("use_already_reviewed")

    before_text, before_cut = _sanitize(before, MAX_EVIDENCE_CHARS)
    after_text, after_cut = _sanitize(after, MAX_EVIDENCE_CHARS)
    reference_text, reference_cut = _sanitize(reference, MAX_EVIDENCE_CHARS)
    note_text, note_cut = _sanitize(note, MAX_EVIDENCE_CHARS)

    if row.verdict is None:
        row.verdict = decision
        row.reviewed_at = get_utc_now()
    # Evidence is recorded on first review and refreshed only when the caller
    # supplies it, so a bare repeat cannot erase what was already captured.
    if before_text is not None:
        row.before_text = before_text
    if after_text is not None:
        row.after_text = after_text
    if reference_text is not None:
        row.reference = reference_text
    if note_text is not None:
        row.note = note_text
    if before_cut or after_cut or reference_cut or note_cut:
        row.evidence_truncated = True
    await db.flush()

    payload: dict[str, Any] = {"use": _use_payload(row), "trash": None}
    if decision == USE_VERDICT_REJECT:
        # Reject is the only path that blocks a revision without a separate
        # trash call.  The reason is a fixed marker, not caller text, so the
        # untrusted note is not copied into a second surface.
        payload["trash"] = await trash(
            db,
            owner,
            name=row.name,
            revision=row.revision,
            reason="review_reject",
            skill_id=row.skill_id,
            updated_at=row.source_updated_at,
            use_id=target,
        )
    return payload


async def trash(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    revision: str,
    reason: str | None = None,
    skill_id: UUID | None = None,
    updated_at: str | None = None,
    use_id: UUID | None = None,
) -> dict[str, Any]:
    """Block one exact revision for one owner.

    Idempotent.  Trashing an already-trashed revision returns the existing
    record and never moves ``expires_at``, so repeated trashing cannot postpone
    the tombstone.  Re-trashing a restored revision starts a fresh window.
    ``skill_id``/``updated_at`` are optional source evidence for the later
    guarded cleanup; they are recorded but never used to delete anything here.
    """
    owner = _owner(user_id)
    canonical = _name(name)
    rev = _revision(revision)
    clean_reason, _ = _sanitize(reason, MAX_REASON_CHARS)
    skill = _optional_uuid(skill_id, "invalid_skill_id")
    source_updated = _source_updated_at(updated_at)
    origin_use = _optional_uuid(use_id, "invalid_use_id")

    now = get_utc_now()
    existing = await _get_trash_row(db, owner, rev, for_update=True)

    if existing is not None:
        if existing.state == TRASH_STATE_EXPIRED:
            # Already a permanent tombstone: the desired end state holds.
            return _trash_payload(existing, created=False, now=now)
        if existing.state == TRASH_STATE_TRASHED:
            if str(existing.name) != canonical:
                # Same content revision under a different name is a real
                # inconsistency; blocking is per revision, so surface it.
                _fail("revision_name_conflict")
            # Fill missing source evidence only.  Timestamps are untouched.
            if existing.skill_id is None and skill is not None:
                existing.skill_id = skill
            if existing.source_updated_at is None and source_updated is not None:
                existing.source_updated_at = source_updated
            if existing.use_id is None and origin_use is not None:
                existing.use_id = origin_use
            if existing.reason is None and clean_reason is not None:
                existing.reason = clean_reason
            await db.flush()
            return _trash_payload(existing, created=False, now=now)

        # Restored -> a new trash event with its own full window.
        existing.state = TRASH_STATE_TRASHED
        existing.name = canonical
        existing.reason = clean_reason
        existing.trashed_at = now
        existing.expires_at = now + timedelta(days=RETENTION_DAYS)
        existing.expired_at = None
        existing.restored_at = None
        existing.purged_at = None
        existing.purge_skipped_reason = None
        existing.use_id = origin_use
        if skill is not None:
            existing.skill_id = skill
        if source_updated is not None:
            existing.source_updated_at = source_updated
        await db.flush()
        return _trash_payload(existing, created=True, now=now)

    values = {
        "user_id": owner,
        "revision": rev,
        "name": canonical,
        "state": TRASH_STATE_TRASHED,
        "reason": clean_reason,
        "use_id": origin_use,
        "skill_id": skill,
        "source_updated_at": source_updated,
        "trashed_at": now,
        "expires_at": now + timedelta(days=RETENTION_DAYS),
        "created_at": now,
        "updated_at": now,
    }
    created = True
    statement = _insert_ignoring_conflict(db, SkillRevisionTrash, values, ["user_id", "revision"])
    if statement is not None:
        result = await db.execute(statement)
        # rowcount is 1 when inserted and 0 when the conflict clause skipped it.
        created = bool(result.rowcount)
        await db.flush()
    else:
        db.add(SkillRevisionTrash(**values))
        await db.flush()

    stored = await _get_trash_row(db, owner, rev)
    if stored is None:
        _fail("trash_record_conflict")
    return _trash_payload(stored, created=created, now=now)


async def restore(db: AsyncSession, user_id: UUID, *, revision: str) -> dict[str, Any]:
    """Restore a trashed revision inside its window.

    At or after the boundary the revision is not restorable; the caller gets
    ``revision_expired`` and the row remains a permanent tombstone.  The sweep
    records the transition, but the boundary itself is authoritative.
    """
    owner = _owner(user_id)
    rev = _revision(revision)

    row = await _get_trash_row(db, owner, rev, for_update=True)
    if row is None:
        _fail("revision_not_found")

    now = get_utc_now()
    if row.state == TRASH_STATE_EXPIRED:
        _fail("revision_expired")
    if row.state == TRASH_STATE_RESTORED:
        return _trash_payload(row, created=False, now=now)

    expires_at = _as_utc(row.expires_at)
    if expires_at is None or expires_at <= now:
        _fail("revision_expired")

    row.state = TRASH_STATE_RESTORED
    row.restored_at = now
    await db.flush()
    return _trash_payload(row, created=False, now=now)


async def list_trash(
    db: AsyncSession,
    user_id: UUID,
    *,
    limit: int = 20,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List this owner's trash records, newest first.  Read-only."""
    owner = _owner(user_id)
    bounded_limit = _bounded_int(limit, code="invalid_limit", minimum=1, maximum=MAX_TRASH_LIMIT)
    bounded_offset = _bounded_int(offset, code="invalid_offset", minimum=0, maximum=1_000_000)

    result = await db.execute(
        select(SkillRevisionTrash)
        .where(SkillRevisionTrash.user_id == owner)
        .order_by(SkillRevisionTrash.trashed_at.desc(), SkillRevisionTrash.revision.asc())
        .limit(bounded_limit)
        .offset(bounded_offset)
    )
    now = get_utc_now()
    return [_trash_payload(row, created=False, now=now) for row in result.scalars().all()]


async def list_uses(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """List this owner's recorded uses, newest first.  Read-only."""
    owner = _owner(user_id)
    bounded_limit = _bounded_int(limit, code="invalid_limit", minimum=1, maximum=MAX_USE_LIMIT)
    canonical = _name(name) if name is not None else None

    query = select(SkillUseLedger).where(SkillUseLedger.user_id == owner)
    if canonical is not None:
        query = query.where(SkillUseLedger.name == canonical)
    query = query.order_by(SkillUseLedger.used_at.desc(), SkillUseLedger.use_id.asc()).limit(bounded_limit)

    result = await db.execute(query)
    return [_use_payload(row) for row in result.scalars().all()]


# --------------------------------------------------------------------------
# scheduled sweep (non-destructive) and guarded reclamation (destructive)
# --------------------------------------------------------------------------


async def expire_due_revisions(
    db: AsyncSession,
    *,
    user_id: UUID | None = None,
    limit: int = MAX_SWEEP_LIMIT,
) -> dict[str, Any]:
    """Mark trashed revisions whose window closed as permanent tombstones.

    Non-destructive: no row is deleted and no revision becomes collectible.
    ``user_id=None`` sweeps every owner, which is what the scheduled job does.
    """
    bounded_limit = _bounded_int(limit, code="invalid_limit", minimum=1, maximum=MAX_SWEEP_LIMIT)
    now = get_utc_now()

    query = select(SkillRevisionTrash).where(
        SkillRevisionTrash.state == TRASH_STATE_TRASHED,
        SkillRevisionTrash.expires_at <= now,
    )
    if user_id is not None:
        query = query.where(SkillRevisionTrash.user_id == _owner(user_id))
    query = query.order_by(SkillRevisionTrash.expires_at.asc()).limit(bounded_limit)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)

    rows = list((await db.execute(query)).scalars().all())
    revisions: list[str] = []
    for row in rows:
        row.state = TRASH_STATE_EXPIRED
        row.expired_at = now
        revisions.append(str(row.revision))
    if rows:
        await db.flush()
    return {"expired_count": len(rows), "revisions": revisions}


async def purge_expired_user_skills(
    db: AsyncSession,
    *,
    user_id: UUID | None = None,
    limit: int = 200,
    apply: bool = False,
) -> dict[str, Any]:
    """Delete the exact expired ``UserSkill`` rows this policy admits.

    Admission is narrow and re-verified at deletion time, not trusted from the
    trash record: the row must still exist, still belong to the same owner, have
    the recorded ``skill_id``, and its ``updated_at.isoformat()`` must still
    equal the value captured at trash time.  Anything else is skipped with a
    recorded reason.  No file, package, archive, or other row is touched.

    ``apply=False`` (the default) reports the plan and deletes nothing.
    """
    from kait_os_main.crud.user.crud_user_skills import delete_user_skill
    from kait_os_main.db_models.user_skills import UserSkill

    bounded_limit = _bounded_int(limit, code="invalid_limit", minimum=1, maximum=MAX_SWEEP_LIMIT)
    now = get_utc_now()

    query = select(SkillRevisionTrash).where(
        SkillRevisionTrash.state == TRASH_STATE_EXPIRED, SkillRevisionTrash.purged_at.is_(None),
        SkillRevisionTrash.purge_skipped_reason.is_(None),
    )
    if user_id is not None:
        query = query.where(SkillRevisionTrash.user_id == _owner(user_id))
    query = query.order_by(SkillRevisionTrash.expires_at.asc()).limit(bounded_limit)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)

    rows = list((await db.execute(query)).scalars().all())
    report: dict[str, Any] = {
        "apply": bool(apply),
        "candidates": len(rows),
        "purged": [],
        "skipped": [],
        "deleted_anything": False,
    }

    for row in rows:
        if row.purged_at is not None:
            continue
        if row.skill_id is None or not row.source_updated_at:
            report["skipped"].append({"revision": str(row.revision), "reason": "no_source_evidence"})
            if apply:
                row.purge_skipped_reason = "no_source_evidence"
            continue

        # Read the live timestamp as a column value, not an ORM entity: an entity
        # already present in this session's identity map could otherwise supply a
        # stale ``updated_at`` and let the guard pass on data that has changed.
        live_updated = (
            await db.execute(
                select(UserSkill.updated_at).with_for_update().where(
                    UserSkill.user_id == row.user_id,
                    UserSkill.skill_id == row.skill_id,
                )
            )
        ).scalar_one_or_none()
        if live_updated is None:
            report["skipped"].append({"revision": str(row.revision), "reason": "source_absent"})
            if apply:
                row.purged_at = now
                row.purge_skipped_reason = "source_absent"
            continue

        if not _same_instant(row.source_updated_at, live_updated):
            # The owner edited (or replaced) the row after the trash event, so
            # this is no longer the reviewed artifact.  Keep it.
            report["skipped"].append({"revision": str(row.revision), "reason": "source_modified"})
            if apply:
                row.purge_skipped_reason = "source_modified"
            continue

        report["purged"].append(
            {"revision": str(row.revision), "skill_id": str(row.skill_id), "name": str(row.name)}
        )
        if apply:
            await delete_user_skill(db, row.user_id, row.skill_id)
            row.purged_at = now
            row.purge_skipped_reason = None

    if apply:
        report["deleted_anything"] = bool(report["purged"])
        await db.flush()
    return report
