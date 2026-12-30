from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import BOARD_COMPACTION_HANDOFF_RECORDER, BOARD_EVENT_PUBLISHER, BOARD_SERVICE


class _BoardServicePort:
    """Lazy proxy retaining the Board service's method-level interface in Core."""

    def __getattr__(self, name: str) -> Any:
        return getattr(require_provider(BOARD_SERVICE)(), name)


def get_board_service() -> Any:
    """Return a fresh lazy Board service proxy through the runtime-port boundary."""
    return _BoardServicePort()


async def publish_board_event(
    *,
    user_id: Any,
    owner_profile_id: Any,
    event_name: str,
    data: dict[str, Any],
) -> bool:
    """Publish a Board event without importing the Services implementation in Core."""
    provider = require_provider(BOARD_EVENT_PUBLISHER)
    return await provider(
        user_id=user_id,
        owner_profile_id=owner_profile_id,
        event_name=event_name,
        data=data,
    )


async def record_board_compaction_handoffs_best_effort(
    *,
    db_session: Any,
    user_id: Any,
    session_id: Any,
    snapshot_id: str,
    descriptors: Any,
) -> Any:
    """Record post-commit Board handoffs through the narrow Board runtime port."""
    provider = require_provider(BOARD_COMPACTION_HANDOFF_RECORDER)
    return await provider(
        db_session=db_session,
        user_id=user_id,
        session_id=session_id,
        snapshot_id=snapshot_id,
        descriptors=descriptors,
    )
