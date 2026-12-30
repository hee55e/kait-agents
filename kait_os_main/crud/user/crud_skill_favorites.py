"""Account-owned Skill UI favorites in the existing User.profile_data store.

No processor, binding, activation, permission or invocation state is read/written.
The caller owns commit/rollback. CAS protects parallel per-name mutations across
processes (not just tasks) and preserves unrelated profile keys.
"""
from __future__ import annotations

import asyncio
from uuid import UUID

from sqlalchemy import Text, cast, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.db_models.user import User

FAVORITE_SKILL_NAMES_KEY = 'favorite_skill_names'
_MAX_CAS_ATTEMPTS = 32


class SkillFavoritesConflict(Exception):
    """A bounded optimistic update could not acquire a stable profile version."""


class SkillFavoritesUserMissing(Exception):
    """The authenticated account no longer exists."""


def _names(profile: object) -> list[str]:
    raw = profile.get(FAVORITE_SKILL_NAMES_KEY) if isinstance(profile, dict) else None
    if not isinstance(raw, list):
        return []
    names = set()
    for value in raw:
        if not isinstance(value, str):
            continue
        try:
            names.add(normalize_skill_name(value))
        except ValueError:
            continue
    return sorted(names)


async def _profile_snapshot(db: AsyncSession, user_id: UUID):
    # Text is an exact DB-side version token, not Python re-serialization: this
    # also handles legacy JSON whitespace, SQL NULL and JSON null on SQLite/PG.
    result = await db.execute(select(User.profile_data, cast(User.profile_data, Text).label("profile_token")).where(User.user_id == user_id))
    row = result.one_or_none()
    if row is None:
        raise SkillFavoritesUserMissing()
    return row


async def get_skill_favorites(db: AsyncSession, user_id: UUID) -> list[str]:
    profile, _ = await _profile_snapshot(db, user_id)
    # No catalog filtering: stale names remain removable, even without the old
    # workspace/processor. GET never mutates persistent data.
    return _names(profile)


async def set_skill_favorite(db: AsyncSession, user_id: UUID, skill_name: str, favorite: bool) -> list[str]:
    name = normalize_skill_name(skill_name)
    for attempt in range(_MAX_CAS_ATTEMPTS):
        profile, token = await _profile_snapshot(db, user_id)
        names = set(_names(profile))
        names.add(name) if favorite else names.discard(name)
        normalized = sorted(names)
        next_profile = dict(profile) if isinstance(profile, dict) else {}
        next_profile[FAVORITE_SKILL_NAMES_KEY] = normalized
        if next_profile == profile:
            return normalized
        version = cast(User.profile_data, Text)
        result = await db.execute(
            update(User).where(User.user_id == user_id, version.is_(None) if token is None else version == token)
            .values(profile_data=next_profile).execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            return normalized
        # No rollback/commit here: do not close another owner's transaction.
        await asyncio.sleep(min(0.001 * (attempt + 1), 0.02))
    raise SkillFavoritesConflict()
