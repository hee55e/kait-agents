"""Bounded observed-external-actor read model for personal chat sessions.

This module projects durable `ChatMessage.message_metadata.actor` rows. It does
not define membership, access, invitation, role, or online presence.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from kait_os_main.core.common.message_actor import get_actor_metadata
from kait_os_main.core.common.repositories.message_repository import MessageRepository
from kait_os_main.utils.text_coercion import coerce_optional_text

SESSION_OBSERVED_ACTOR_SCHEMA = "kait.session_observed_actors.v1"
DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT = 500
MAX_SESSION_OBSERVED_ACTOR_SCAN_LIMIT = 1000


def _read_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    return getattr(row, key, default)


def _timestamp_text(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return coerce_optional_text(value)


def _is_synthetic_metadata(metadata: dict[str, Any]) -> bool:
    payload_kind = str(metadata.get("payload_kind") or metadata.get("payloadKind") or "").strip().lower()
    return payload_kind == "summary_context" or metadata.get("synthetic") is True


def _normalize_scan_limit(scan_limit: int | None) -> int:
    if isinstance(scan_limit, bool):
        return DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT
    try:
        parsed = int(scan_limit) if scan_limit is not None else DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT
    except (TypeError, ValueError):
        return DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT
    return max(1, min(parsed, MAX_SESSION_OBSERVED_ACTOR_SCAN_LIMIT))


def project_session_observed_external_actors(
    rows: list[Any],
    *,
    scan_limit: int,
) -> dict[str, Any]:
    """Project newest-first durable rows into stable observed external senders."""

    normalized_scan_limit = _normalize_scan_limit(scan_limit)
    bounded_rows = rows[:normalized_scan_limit]
    actors: list[dict[str, Any]] = []
    seen_actor_ids: set[str] = set()

    for row in bounded_rows:
        metadata_value = _read_value(row, "message_metadata", {})
        metadata = metadata_value if isinstance(metadata_value, dict) else {}
        if _is_synthetic_metadata(metadata):
            continue

        actor = get_actor_metadata(metadata)
        if not actor or actor.get("kind") != "external_user":
            continue

        actor_id = coerce_optional_text(actor.get("account_id")) or coerce_optional_text(actor.get("id"))
        if not actor_id or actor_id in seen_actor_ids:
            continue

        message_order = _read_value(row, "message_order")
        if not isinstance(message_order, int) or isinstance(message_order, bool) or message_order < 0:
            continue

        seen_actor_ids.add(actor_id)
        actors.append(
            {
                "id": actor_id,
                "name": coerce_optional_text(actor.get("name")),
                "last_seen_at": _timestamp_text(_read_value(row, "timestamp"))
                or _timestamp_text(_read_value(row, "created_at")),
                "last_message_order": message_order,
            }
        )

    return {
        "observed_external_actors": actors,
        "observation_scope": {
            "kind": "recent_durable_rows",
            "scan_limit": normalized_scan_limit,
            "scanned_rows": len(bounded_rows),
            "truncated": len(rows) > normalized_scan_limit,
        },
    }


async def build_session_observed_actor_projection(
    *,
    db: Any,
    session_id: UUID,
    scan_limit: int = DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT,
) -> dict[str, Any]:
    """Load bounded durable rows and return the authenticated route projection."""

    normalized_scan_limit = _normalize_scan_limit(scan_limit)
    rows = await MessageRepository(db).list_session_actor_projection_rows(
        session_id=session_id,
        scan_limit=normalized_scan_limit,
    )
    projection = project_session_observed_external_actors(rows, scan_limit=normalized_scan_limit)
    return {
        "schema": SESSION_OBSERVED_ACTOR_SCHEMA,
        "session_id": str(session_id),
        **projection,
    }


__all__ = [
    "DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT",
    "MAX_SESSION_OBSERVED_ACTOR_SCAN_LIMIT",
    "SESSION_OBSERVED_ACTOR_SCHEMA",
    "build_session_observed_actor_projection",
    "project_session_observed_external_actors",
]
