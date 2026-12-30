from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import AI_ACTIVE_WORK_INDEX_PROJECTOR, SYSTEM_CONTEXT_FILTER_SEED_RUNNER


async def ensure_system_context_filters(db_session: Any, available_filters: dict[str, Any]) -> dict[str, Any]:
    provider = require_provider(SYSTEM_CONTEXT_FILTER_SEED_RUNNER)
    return await provider(db_session, available_filters=available_filters)


async def project_ai_active_work_index(
    db_session: Any,
    *,
    user_id: Any,
    ai_instance_id: Any,
    current_session_id: Any,
    current_execution_id: Any = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    provider = require_provider(AI_ACTIVE_WORK_INDEX_PROJECTOR)
    return await provider(
        db_session,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        current_session_id=current_session_id,
        current_execution_id=current_execution_id,
        config=config,
    )
