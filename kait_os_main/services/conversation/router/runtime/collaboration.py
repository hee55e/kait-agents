"""Session-scoped collaboration read-model for thin Studio clients.

This module composes existing bounded conversation history and delegated worker
activity owners. It does not create a participant registry or a second runtime.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.message_actor import get_actor_metadata, with_actor_metadata
from kait_os_main.core.execution.delegation_obligation import list_delegated_worker_activity_for_session
from kait_os_main.utils.text_coercion import coerce_optional_text
from kait_os_main.utils.text_truncation import truncate_text_middle

COLLABORATION_PROJECTION_SCHEMA = "kait.session_collaboration_projection.v1"
COLLABORATION_ACTIVITY_CONTENT_MAX_CHARS = 2000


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


def _is_synthetic_message(metadata: dict[str, Any]) -> bool:
    payload_kind = str(metadata.get("payload_kind") or metadata.get("payloadKind") or "").strip().lower()
    return payload_kind == "summary_context" or metadata.get("synthetic") is True


def _normalize_message_metadata(
    row: Any,
    *,
    lead_ai_instance_id: UUID | str | None,
) -> dict[str, Any]:
    metadata_value = _read_value(row, "message_metadata", {})
    metadata = metadata_value if isinstance(metadata_value, dict) else {}
    sender_type = str(_read_value(row, "sender_type", "") or "").strip().lower()
    return with_actor_metadata(
        metadata,
        sender_type=sender_type,
        sender_id=_read_value(row, "user_id"),
        ai_instance_id=_read_value(row, "ai_instance_id") or lead_ai_instance_id,
    )


def project_session_collaboration_history(
    messages: list[Any],
    *,
    lead_ai_instance_id: UUID | str | None,
    activity_limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Project bounded history into normalized participants and recent activity."""

    bounded_activity_limit = max(1, int(activity_limit or 1))
    participants_by_key: dict[str, dict[str, Any]] = {}
    activity: list[dict[str, Any]] = []

    for index, row in enumerate(messages):
        normalized_metadata = _normalize_message_metadata(
            row,
            lead_ai_instance_id=lead_ai_instance_id,
        )
        if _is_synthetic_message(normalized_metadata):
            continue

        actor = get_actor_metadata(normalized_metadata)
        if not actor:
            continue
        actor_kind = str(actor.get("kind") or "").strip()
        if not actor_kind:
            continue

        if actor_kind in {"owner_user", "external_user"}:
            participant_id = coerce_optional_text(actor.get("account_id")) or coerce_optional_text(actor.get("id"))
            participant_name = coerce_optional_text(actor.get("name"))
            participant_key = f"{actor_kind}:{participant_id or participant_name or index}"
            participants_by_key[participant_key] = {
                "key": participant_key,
                "kind": actor_kind,
                "id": participant_id,
                "name": participant_name,
            }

        content = extract_text(_read_value(row, "content", "")).strip()
        if not content:
            continue
        if len(content) > COLLABORATION_ACTIVITY_CONTENT_MAX_CHARS:
            content = truncate_text_middle(
                content,
                max_chars=COLLABORATION_ACTIVITY_CONTENT_MAX_CHARS,
            )

        message_order_value = _read_value(row, "message_order")
        message_order = (
            message_order_value
            if isinstance(message_order_value, int) and not isinstance(message_order_value, bool)
            else None
        )
        message_id = coerce_optional_text(_read_value(row, "message_id")) or coerce_optional_text(
            _read_value(row, "id")
        )
        activity.append(
            {
                "key": message_id or f"{message_order if message_order is not None else index}:{actor_kind}",
                "actor_kind": actor_kind,
                "actor_id": coerce_optional_text(actor.get("id")) or coerce_optional_text(actor.get("account_id")),
                "actor_name": coerce_optional_text(actor.get("name")),
                "content": content,
                "timestamp": _timestamp_text(_read_value(row, "timestamp"))
                or _timestamp_text(_read_value(row, "created_at")),
                "message_order": message_order,
            }
        )

    return list(participants_by_key.values()), activity[-bounded_activity_limit:]


async def build_session_collaboration_projection(
    *,
    persistence_service: Any,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    lead_ai_instance_id: UUID | None,
    history_limit: int,
    activity_limit: int,
    worker_limit: int,
    worker_scan_limit: int,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Compose one session collaboration snapshot from existing canonical owners."""

    messages: list[Any] = []
    workers: list[dict[str, Any]] = []
    unavailable_sources: list[str] = []
    active_logger = logger or logging.getLogger(__name__)

    try:
        messages = await persistence_service.get_conversation_history(session_id, limit=history_limit)
    except Exception as exc:  # Partial read-model availability is explicit in the response.
        unavailable_sources.append("history")
        active_logger.warning(
            "Session collaboration history projection unavailable: session_id=%s error=%s",
            session_id,
            type(exc).__name__,
        )

    try:
        workers = await list_delegated_worker_activity_for_session(
            db=db,
            user_id=user_id,
            session_id=session_id,
            limit=worker_limit,
            scan_limit=worker_scan_limit,
        )
    except Exception as exc:  # Keep history/participants useful when the worker ledger is degraded.
        unavailable_sources.append("workers")
        active_logger.warning(
            "Session collaboration worker projection unavailable: session_id=%s error=%s",
            session_id,
            type(exc).__name__,
        )

    participants, activity = project_session_collaboration_history(
        messages,
        lead_ai_instance_id=lead_ai_instance_id,
        activity_limit=activity_limit,
    )
    return {
        "schema": COLLABORATION_PROJECTION_SCHEMA,
        "session_id": str(session_id),
        "lead_ai_instance_id": str(lead_ai_instance_id) if lead_ai_instance_id else None,
        "participants": participants,
        "activity": activity,
        "workers": workers,
        "history_limit": history_limit,
        "activity_limit": activity_limit,
        "worker_limit": worker_limit,
        "unavailable_sources": unavailable_sources,
    }


__all__ = [
    "COLLABORATION_PROJECTION_SCHEMA",
    "build_session_collaboration_projection",
    "project_session_collaboration_history",
]
