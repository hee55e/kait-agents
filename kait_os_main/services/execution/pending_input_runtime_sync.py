from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputProjectionReservation,
    commit_execution_input_injection_projection,
    prepare_execution_input_injection_projection,
    release_execution_input_injection_projection,
)
from kait_os_main.core.runtime.service_ports import get_event_bus
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.services.execution.pending_input_runtime_state import (
    PendingInputProjectionDisposition,
    normalize_pending_input_injection_snapshot,
    project_execution_pending_input_injection_state,
    reconcile_personal_steering_local_projection,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)

logger = logging.getLogger(__name__)


async def _publish_execution_pending_input_signal(
    execution_id: UUID,
    *,
    pending_count: int,
    payload: dict[str, Any] | None,
    source: str,
) -> bool:
    normalized_payload = normalize_pending_input_injection_snapshot(payload)
    if pending_count <= 0 or normalized_payload is None:
        return False

    bus = get_event_bus()
    event = {
        "event": EventType.EXECUTION_PENDING_INPUT_APPENDED.value,
        "data": {
            "execution_id": str(execution_id),
            "pending_count": int(pending_count),
            "payload": normalized_payload,
            "source": source,
        },
    }

    try:
        async with bus:
            await bus.publish(str(execution_id), event)
        return True
    except Exception as exc:
        logger.warning(
            "[PendingInputRuntimeSync] Failed to publish pending input signal: execution=%s error=%s",
            execution_id,
            exc,
        )
        return False


async def publish_execution_pending_input_runtime_snapshot(
    execution_id: str | UUID,
    *,
    source: str,
) -> bool:
    execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))

    try:
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            state = await crud_execution_state.get_execution_state(db, execution_uuid)
            if not state or not state.session_id:
                return False

            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=state.user_id,
                session_id=state.session_id,
                source=source,
                execution_id=execution_uuid,
                owner_profile_id=state.ai_instance_id,
            )
            return True
    except Exception as exc:
        logger.warning(
            "[PendingInputRuntimeSync] Failed to publish pending input runtime snapshot: execution=%s error=%s",
            execution_uuid,
            exc,
        )
        return False


async def sync_execution_pending_input_runtime_state(
    execution_id: str | UUID,
    payload: dict[str, Any] | None,
    *,
    source: str,
    local_preparation: PendingInputProjectionReservation | None = None,
) -> int:
    execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    execution_id_str = str(execution_uuid)
    preparation = local_preparation or prepare_execution_input_injection_projection(
        execution_id_str,
        payload,
    )
    try:
        # Actor input passes the projection source from the verified envelope,
        # not from the user-supplied payload metadata.
        from kait_os_main.services.execution.actor_input_transition_barrier import is_terminal_fenced_steering_source

        terminal_fenced = is_terminal_fenced_steering_source(source)
        if terminal_fenced:
            projection = await project_execution_pending_input_injection_state(
                execution_uuid, payload, personal_steering=True,
            )
        else:
            projection = await project_execution_pending_input_injection_state(execution_uuid, payload)
        if projection.pending_count <= 0:
            release_execution_input_injection_projection(execution_id_str, preparation)
            return projection.pending_count
        if terminal_fenced:
            pending_count = await reconcile_personal_steering_local_projection(execution_uuid, payload, preparation)
            if pending_count is None:
                release_execution_input_injection_projection(execution_id_str, preparation)
                return 0
        else:
            commit_execution_input_injection_projection(execution_id_str, payload, preparation=preparation)
            pending_count = projection.pending_count
    except BaseException:
        release_execution_input_injection_projection(execution_id_str, preparation)
        raise

    should_publish_projection = (
        projection.disposition is PendingInputProjectionDisposition.APPENDED
        or not preparation.existing
    )
    if should_publish_projection:
        await _publish_execution_pending_input_signal(
            execution_uuid,
            pending_count=pending_count,
            payload=payload,
            source=source,
        )
        await publish_execution_pending_input_runtime_snapshot(
            execution_uuid,
            source=source,
        )
    return pending_count
