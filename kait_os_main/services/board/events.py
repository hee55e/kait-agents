from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.board.contracts import redact_board_payload

logger = logging.getLogger(__name__)

BOARD_EVENT_ALLOWLIST = frozenset(
    {
        "board.created",
        "board.updated",
        "board.checkpointed",
        "board.snapshot_linked",
        "board.archived",
    }
)
_BOARD_EVENT_ACTION_ALLOWLIST = frozenset(
    {"create", "patch", "checkpoint", "restore", "link_snapshot", "archive", "pin_chat_compare"}
)
_BOARD_CHANGED_ID_KEYS = ("frame_ids", "relation_ids", "attachment_ids")
_BOARD_CHANGED_COUNT_KEYS = ("frames", "relations", "attachments")
_MAX_EVENT_IDS_PER_KIND = 100


def _bounded_string(value: Any, *, max_length: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:max_length] if text else None


def build_board_event_payload(data: dict[str, Any] | None) -> dict[str, Any]:
    """Project arbitrary caller data into the Board invalidation receipt schema.

    Realtime delivery is a refetch hint, never a document delta or a second
    persistence surface. Unknown keys and nested Board/user content are dropped.
    """
    source = redact_board_payload(dict(data or {}))
    changed_source = source.get("changed") if isinstance(source.get("changed"), dict) else {}
    counts_source = (
        changed_source.get("counts") if isinstance(changed_source.get("counts"), dict) else {}
    )

    changed: dict[str, Any] = {}
    for key in _BOARD_CHANGED_ID_KEYS:
        raw_ids = changed_source.get(key)
        if not isinstance(raw_ids, list):
            raw_ids = []
        changed[key] = [
            item
            for item in (
                _bounded_string(value, max_length=64)
                for value in raw_ids[:_MAX_EVENT_IDS_PER_KIND]
            )
            if item is not None
        ]
    changed["counts"] = {
        key: max(0, int(counts_source.get(key) or 0))
        for key in _BOARD_CHANGED_COUNT_KEYS
    }
    changed["refetch_required"] = bool(changed_source.get("refetch_required", True))

    action = _bounded_string(source.get("action"), max_length=80)
    if action not in _BOARD_EVENT_ACTION_ALLOWLIST:
        action = None
    status = "committed" if source.get("status") == "committed" else "committed"
    revision = source.get("revision")
    previous_revision = source.get("previous_revision")

    return {
        "source": "native_board",
        "board_id": _bounded_string(source.get("board_id"), max_length=64),
        "revision": int(revision) if revision is not None else None,
        "previous_revision": int(previous_revision) if previous_revision is not None else None,
        "action": action,
        "status": status,
        "changed": changed,
    }


async def publish_board_event(
    *,
    user_id: Any,
    owner_profile_id: Any,
    event_name: str,
    data: dict[str, Any],
) -> bool:
    """Publish an allowlisted bounded invalidation event after commit.

    Delivery failure is deliberately non-authoritative and returns ``False``;
    the committed Board and its revision chain remain the recovery truth.
    """
    if event_name not in BOARD_EVENT_ALLOWLIST:
        logger.warning("[BoardEvents] rejected non-allowlisted event: %s", event_name)
        return False
    normalized_user = _bounded_string(user_id, max_length=64)
    if normalized_user is None:
        logger.warning("[BoardEvents] rejected event without user scope: %s", event_name)
        return False

    event = {"event": event_name, "data": build_board_event_payload(data)}
    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        channel = get_state_event_channel()
        owner = _bounded_string(owner_profile_id, max_length=64)
        if owner:
            await channel.publish_scoped(normalized_user, owner, event)
        await channel.publish(normalized_user, event)
        return True
    except Exception as exc:  # event delivery is not persistence truth
        logger.debug("[BoardEvents] publish failed: %s", exc)
        return False


__all__ = ["BOARD_EVENT_ALLOWLIST", "build_board_event_payload", "publish_board_event"]
