from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import EventType
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.schemas.profile_image import sanitize_profile_image_url_output

logger = logging.getLogger(__name__)

_TERMINAL_SUBSCRIPTION_STATUSES = {"completed", "error", "hitl"}


def build_delegation_execution_events_url(execution_id: UUID | str) -> str:
    return f"/api/execution/events/{execution_id}"


def build_delegation_execution_status_url(execution_id: UUID | str) -> str:
    return f"/api/execution/status/{execution_id}"


def is_delegation_execution_input(input_data: Any) -> bool:
    if not isinstance(input_data, dict):
        return False

    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return False

    source = str(metadata.get("source") or "").strip().lower()
    if source == "agent_delegate_tool":
        return True

    delegation = metadata.get("delegation")
    return isinstance(delegation, dict)


def normalize_delegation_execution_status(
    raw_status: Any,
    *,
    reason_category: Any = None,
) -> str:
    status = str(raw_status or "").strip().lower()
    reason = str(reason_category or "").strip().lower()

    if status == ExecutionStatus.PENDING:
        return "queued"
    if status == ExecutionStatus.RUNNING:
        return "streaming"
    if status == ExecutionStatus.COMPLETED:
        return "completed"
    if status in {ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT}:
        return "error"
    if status == ExecutionStatus.INTERRUPTED:
        return "hitl" if reason == "hitl" else "error"

    if status in {"queued", "streaming", "hitl", "completed", "error"}:
        return status

    return "error"


def derive_delegation_delivery_status(execution_status: str) -> str:
    if execution_status in {"queued", "streaming", "hitl"}:
        return "pending"
    if execution_status == "completed":
        return "persisted"
    return "failed"


async def publish_delegation_session_event(
    *,
    user_id: UUID | str,
    ai_instance_id: UUID | str,
    session_id: UUID | str | None,
    execution_id: UUID | str,
    status: Any,
    reason_category: Any = None,
    ai_name: str | None = None,
    profile_image_url: str | None = None,
    notify: bool | None = None,
) -> None:
    execution_status = normalize_delegation_execution_status(
        status,
        reason_category=reason_category,
    )
    delivery_status = derive_delegation_delivery_status(execution_status)
    if notify is None:
        notify = execution_status in _TERMINAL_SUBSCRIPTION_STATUSES

    payload: dict[str, Any] = {
        "source": "delegation",
        "session_id": str(session_id) if session_id else None,
        "ai_instance_id": str(ai_instance_id),
        "execution_id": str(execution_id),
        "ticket_id": str(execution_id),
        "events_url": build_delegation_execution_events_url(execution_id),
        "status_url": build_delegation_execution_status_url(execution_id),
        "execution_status": execution_status,
        "delivery_status": delivery_status,
        "notify": bool(notify),
    }
    if ai_name:
        payload["ai_name"] = ai_name
    sanitized_profile_image_url = sanitize_profile_image_url_output(profile_image_url)
    if sanitized_profile_image_url:
        payload["profile_image_url"] = sanitized_profile_image_url

    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        channel = get_state_event_channel()
        owner_profile_text = str(ai_instance_id).strip()
        event = {"event": EventType.SESSION_UPDATED.value, "data": payload}
        if owner_profile_text:
            await channel.publish_scoped(
                str(user_id),
                owner_profile_text,
                event,
            )
        await channel.publish(str(user_id), event)
    except Exception as exc:
        logger.debug("[DelegationStateEvents] Failed to publish session_updated: %s", exc)
