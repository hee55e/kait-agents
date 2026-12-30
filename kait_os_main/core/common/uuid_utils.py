from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID


def coerce_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    try:
        return UUID(raw)
    except ValueError:
        return None


def extract_user_id_candidate(user: Any) -> Any | None:
    """Extract user identifier candidate from UUID/string/mapping/ORM/object."""
    if user is None:
        return None

    if isinstance(user, UUID):
        return user
    if isinstance(user, str):
        raw = user.strip()
        return raw or None

    if isinstance(user, Mapping):
        return user.get("user_id") or user.get("id")

    # Optional SQLAlchemy identity extraction (detached-safe).
    try:
        from sqlalchemy import inspect as sa_inspect

        identity = sa_inspect(user).identity
        if identity and identity[0]:
            return identity[0]
    except Exception:
        pass

    for attr in ("user_id", "id"):
        try:
            value = getattr(user, attr, None)
        except Exception:
            value = None
        if value:
            return value
    return None


def resolve_user_uuid(user: Any) -> UUID | None:
    """Resolve user UUID from mapping/ORM/object payload."""
    return coerce_uuid(extract_user_id_candidate(user))


def normalize_uuid_str(value: Any) -> str | None:
    parsed = coerce_uuid(value)
    return str(parsed) if parsed is not None else None
