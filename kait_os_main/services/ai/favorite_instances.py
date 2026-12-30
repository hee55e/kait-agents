from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, TypeVar

from kait_os_main.db_models.user import User

FAVORITE_AI_INSTANCE_IDS_KEY = "favorite_ai_instance_ids"

_T = TypeVar("_T")


def normalize_favorite_ai_instance_ids(raw: Any) -> list[str]:
    """Normalize arbitrary favorite-id payloads into a deduplicated ordered string list."""
    if raw is None:
        return []

    if isinstance(raw, str):
        candidates: Iterable[Any] = [raw]
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        candidates = raw
    else:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        item = str(value or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        normalized.append(item)
    return normalized


def get_user_profile_data(user: User) -> dict[str, Any]:
    profile_data = getattr(user, "profile_data", None)
    return dict(profile_data) if isinstance(profile_data, dict) else {}


def get_favorite_ai_instance_ids(user: User) -> list[str]:
    profile_data = get_user_profile_data(user)
    return normalize_favorite_ai_instance_ids(profile_data.get(FAVORITE_AI_INSTANCE_IDS_KEY))


def set_favorite_ai_instance_ids(user: User, favorite_ai_instance_ids: Iterable[str]) -> list[str]:
    normalized_ids = normalize_favorite_ai_instance_ids(list(favorite_ai_instance_ids))
    profile_data = get_user_profile_data(user)

    if normalized_ids:
        profile_data[FAVORITE_AI_INSTANCE_IDS_KEY] = normalized_ids
    else:
        profile_data.pop(FAVORITE_AI_INSTANCE_IDS_KEY, None)

    user.profile_data = profile_data
    return normalized_ids


def add_favorite_ai_instance_id(user: User, ai_instance_id: str) -> list[str]:
    current_ids = get_favorite_ai_instance_ids(user)
    return set_favorite_ai_instance_ids(user, [*current_ids, ai_instance_id])


def remove_favorite_ai_instance_id(user: User, ai_instance_id: str) -> list[str]:
    normalized_target = str(ai_instance_id or "").strip()
    if not normalized_target:
        return get_favorite_ai_instance_ids(user)

    current_ids = [item for item in get_favorite_ai_instance_ids(user) if item != normalized_target]
    return set_favorite_ai_instance_ids(user, current_ids)


def apply_ai_instance_favorite_flags(instances: Sequence[_T], favorite_ai_instance_ids: Iterable[str]) -> list[_T]:
    favorite_ids = set(normalize_favorite_ai_instance_ids(list(favorite_ai_instance_ids)))
    for instance in instances:
        instance_id = str(getattr(instance, "ai_instance_id", "") or "").strip()
        setattr(instance, "is_favorite", bool(instance_id and instance_id in favorite_ids))
    return list(instances)


def apply_ai_instance_favorite_flag(instance: _T, favorite_ai_instance_ids: Iterable[str]) -> _T:
    apply_ai_instance_favorite_flags([instance], favorite_ai_instance_ids)
    return instance
