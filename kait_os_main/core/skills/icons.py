"""Account-scoped presentation icons for Skill names.

What this module owns
---------------------
* one row per ``(user_id, name)`` in ``skill_icons``;
* validation of the stored image reference through the shared profile-image
  validator, so a Skill icon obeys the same limits as a user/AI profile image.

What this module does not own
-----------------------------
Admission, binding, activation, trash, invocation, the runtime ``SkillManifest``,
or the request-snapshot fingerprint. An icon is presentation metadata: it is
never part of the manifest and never changes a snapshot fingerprint. The
``/available`` catalog ETag does mix in an icon digest so an icon edit is not
served stale from a 304; that digest is computed by the router, not here.

Transaction contract
--------------------
Every function takes an existing ``AsyncSession``, flushes, and returns. It
never commits, rolls back, or closes the caller's transaction. Failures raise
:class:`SkillIconError`, a ``ValueError`` subclass carrying a fixed ``code``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.db_models.skill_icons import SkillIcon
from kait_os_main.schemas.profile_image import (
    sanitize_profile_image_url_output,
    validate_profile_image_url_input,
)
from kait_os_main.utils.datetime_utils import get_utc_now

__all__ = [
    "SkillIconError",
    "clear_icon",
    "icon_map",
    "list_icons",
    "set_icon",
]

_INVALID_ICON_MESSAGE = (
    "Skill icon must be an http(s) URL, an uploaded /api/v1/assets/images/ path, "
    "or a base64 data:image URL."
)


class SkillIconError(ValueError):
    """Skill icon failure carrying a fixed, documented ``code``."""

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        self.message = message or f"skill_icon:{code}"
        super().__init__(self.message)


def _fail(code: str, message: str | None = None) -> None:
    raise SkillIconError(code, message)


def _owner(user_id: Any) -> UUID:
    if isinstance(user_id, UUID):
        return user_id
    try:
        return UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        _fail("invalid_user_id", "Skill icon owner is not a valid account id.")
        raise  # pragma: no cover - _fail always raises


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("invalid_name", "Skill name is required.")
    try:
        return normalize_skill_name(value)
    except ValueError:
        _fail("invalid_name", "Skill name is not a valid canonical Skill name.")
        raise  # pragma: no cover


def _skill_message(message: str) -> str:
    """Restate a shared profile-image validator message for Skill icons."""
    return message.replace("profile_image_url", "Skill icon")


def _icon_url(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        _fail("invalid_icon_url", "Skill icon URL is required; clear the icon to remove it.")
    if not isinstance(value, str):
        _fail("invalid_icon_url", _INVALID_ICON_MESSAGE)
    try:
        canonical = validate_profile_image_url_input(value)
    except ValueError as exc:
        _fail("invalid_icon_url", _skill_message(str(exc)))
        raise  # pragma: no cover
    # The shared input validator only length-checks non-data URLs, so confirm
    # the value survives the same output sanitizer every read path applies.
    # Without this a javascript:/file: string would store and then vanish.
    safe = sanitize_profile_image_url_output(canonical)
    if safe is None:
        _fail("invalid_icon_url", _INVALID_ICON_MESSAGE)
    return safe


def _dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else ""


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _payload(row: SkillIcon) -> dict[str, Any]:
    return {
        "name": str(row.name),
        # Re-sanitize on read: a row written by an older build must never reach
        # the browser as an unsupported scheme.
        "icon_url": sanitize_profile_image_url_output(row.icon_url),
        "updated_at": _iso(row.updated_at),
    }


async def _get_row(db: AsyncSession, user_id: UUID, name: str) -> SkillIcon | None:
    result = await db.execute(
        select(SkillIcon).where(SkillIcon.user_id == user_id, SkillIcon.name == name)
    )
    return result.scalar_one_or_none()


async def set_icon(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    icon_url: str,
) -> dict[str, Any]:
    """Record or replace this account's icon for one Skill name."""
    owner = _owner(user_id)
    canonical = _name(name)
    clean = _icon_url(icon_url)

    now = get_utc_now()
    existing = await _get_row(db, owner, canonical)
    if existing is not None:
        existing.icon_url = clean
        existing.updated_at = now
        await db.flush()
        return _payload(existing)

    values = {
        "user_id": owner,
        "name": canonical,
        "icon_url": clean,
        "created_at": now,
        "updated_at": now,
    }
    statement = None
    dialect = _dialect_name(db)
    if dialect == "postgresql":
        statement = _pg_insert(SkillIcon).values(**values).on_conflict_do_nothing(
            index_elements=["user_id", "name"]
        )
    elif dialect == "sqlite":
        statement = _sqlite_insert(SkillIcon).values(**values).on_conflict_do_nothing(
            index_elements=["user_id", "name"]
        )
    if statement is not None:
        await db.execute(statement)
        await db.flush()
    else:
        db.add(SkillIcon(**values))
        await db.flush()

    stored = await _get_row(db, owner, canonical)
    if stored is None:
        _fail("icon_record_conflict", "Skill icon could not be stored; retry the request.")
    return _payload(stored)


async def clear_icon(
    db: AsyncSession,
    user_id: UUID,
    *,
    name: str,
) -> dict[str, Any]:
    """Remove this account's icon for one Skill name.

    Removing an absent icon is not an error: the caller's intent (no icon) is
    already satisfied.
    """
    owner = _owner(user_id)
    canonical = _name(name)

    existing = await _get_row(db, owner, canonical)
    if existing is None:
        return {"name": canonical, "icon_url": None, "removed": False}
    await db.delete(existing)
    await db.flush()
    return {"name": canonical, "icon_url": None, "removed": True}


async def list_icons(
    db: AsyncSession,
    user_id: UUID,
    *,
    names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """List this account's Skill icons, ordered by Skill name."""
    owner = _owner(user_id)
    query = select(SkillIcon).where(SkillIcon.user_id == owner)
    if names is not None:
        canonical = [_name(item) for item in names]
        if not canonical:
            return []
        query = query.where(SkillIcon.name.in_(canonical))
    result = await db.execute(query)

    items: list[dict[str, Any]] = []
    for row in result.scalars().all():
        payload = _payload(row)
        if payload["icon_url"] is None:
            continue
        items.append(payload)
    items.sort(key=lambda item: item["name"])
    return items


async def icon_map(
    db: AsyncSession,
    user_id: UUID,
    *,
    names: list[str] | None = None,
) -> dict[str, str]:
    """Return ``{skill_name: icon_url}`` for this account."""
    return {
        item["name"]: item["icon_url"]
        for item in await list_icons(db, user_id, names=names)
    }
