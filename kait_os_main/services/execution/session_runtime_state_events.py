from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.execution_status import ExecutionStatusValues
from kait_os_main.core.common.events import EventType
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.services.execution import execution_liveness_reconciliation
from kait_os_main.services.execution.hitl_runtime_state import (
    build_session_hitl_residue,
    build_session_hitl_residue_batch,
    build_session_live_hitl_actionability,
    build_session_live_hitl_actionability_batch,
)
from kait_os_main.services.execution.pending_input_runtime_state import (
    extract_execution_pending_input_injections,
    extract_execution_pending_input_injection_revision,
)
from kait_os_main.services.events.state_event_channel import get_state_event_channel

logger = logging.getLogger(__name__)

SESSION_RUNTIME_KIND = "execution_runtime"


def _to_uuid(value: UUID | str | None) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return UUID(text)
    except Exception:
        return None


def _get_async_session_local():
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal


async def _list_active_execution_states_for_session(
    *,
    db: AsyncSession,
    session_id: UUID,
    user_id: UUID,
) -> list[object]:
    reconciled_count = await execution_liveness_reconciliation.reconcile_stale_executions_for_session(
        db,
        session_id=session_id,
        user_id=user_id,
    )
    if reconciled_count:
        await db.commit()
    active_states = await crud_execution_state.get_active_executions_for_session(
        db,
        session_id=session_id,
        user_id=user_id,
    )
    return list(active_states)


def normalize_runtime_execution_source(input_data: Any) -> str:
    if not isinstance(input_data, dict):
        return "chat"

    source = str(input_data.get("source") or "").strip().lower()
    metadata = input_data.get("metadata") if isinstance(input_data.get("metadata"), dict) else {}
    metadata_source = str(metadata.get("source") or "").strip().lower()

    if source == "trigger" or metadata_source == "trigger":
        return "trigger"

    if (
        source == "delegation"
        or metadata_source == "agent_delegate_tool"
        or isinstance(metadata.get("delegation"), dict)
    ):
        return "delegation"

    return "chat"


def build_runtime_execution_source_fields(
    active_states: list[object],
    selected_execution_id: UUID | str | None = None,
) -> tuple[list[str], dict[str, str], str | None]:
    execution_ids: list[str] = []
    execution_sources: dict[str, str] = {}

    for state in active_states:
        execution_id = getattr(state, "execution_id", None)
        if execution_id is None:
            continue
        execution_id_text = str(execution_id).strip()
        if not execution_id_text:
            continue
        execution_ids.append(execution_id_text)
        execution_sources[execution_id_text] = normalize_runtime_execution_source(
            getattr(state, "input_data", None)
        )

    selected_execution_text = str(selected_execution_id).strip() if selected_execution_id else ""
    if selected_execution_text and selected_execution_text in execution_sources:
        selected_source = execution_sources[selected_execution_text]
    elif execution_ids:
        selected_source = execution_sources.get(execution_ids[-1])
    else:
        selected_source = None

    return execution_ids, execution_sources, selected_source


def build_runtime_pending_input_fields(
    active_states: list[object],
    selected_execution_id: UUID | str | None = None,
) -> tuple[int, list[dict[str, Any]], int]:
    if not active_states:
        return 0, [], 0

    selected_execution_text = str(selected_execution_id).strip() if selected_execution_id else ""
    selected_state = None
    if selected_execution_text:
        for state in active_states:
            execution_id = getattr(state, "execution_id", None)
            if str(execution_id or "").strip() == selected_execution_text:
                selected_state = state
                break
    if selected_state is None:
        selected_state = active_states[-1]

    pending_input_injections = extract_execution_pending_input_injections(
        getattr(selected_state, "run_cache", None)
    )
    pending_input_revision = extract_execution_pending_input_injection_revision(
        getattr(selected_state, "run_cache", None)
    )
    return len(pending_input_injections), pending_input_injections, pending_input_revision


def derive_runtime_ai_instance_id(
    active_states: list[object],
    selected_execution_id: UUID | str | None = None,
) -> str | None:
    if not active_states:
        return None

    selected_execution_text = str(selected_execution_id).strip() if selected_execution_id else ""
    selected_state = None
    if selected_execution_text:
        for state in active_states:
            execution_id = getattr(state, "execution_id", None)
            if str(execution_id or "").strip() == selected_execution_text:
                selected_state = state
                break
    if selected_state is None:
        selected_state = active_states[-1]

    ai_instance_id = getattr(selected_state, "ai_instance_id", None)
    ai_instance_text = str(ai_instance_id or "").strip()
    return ai_instance_text or None


def _matches_owner_scope(ai_instance_id: object, owner_profile_id: str | UUID | None) -> bool:
    if owner_profile_id is None:
        return True
    owner_text = str(owner_profile_id).strip()
    if not owner_text:
        return True
    return str(ai_instance_id or "").strip() == owner_text


def derive_runtime_execution_status(
    active_states: list[object],
    *,
    runtime_actionability: dict[str, Any] | None = None,
    runtime_residue: dict[str, Any] | None = None,
    selected_execution_id: UUID | str | None = None,
) -> str | None:
    if runtime_actionability:
        return "hitl"
    if not active_states:
        return "interrupted" if runtime_residue else None

    selected_execution_text = str(selected_execution_id).strip() if selected_execution_id else ""
    selected_state = None
    if selected_execution_text:
        for state in active_states:
            execution_id = getattr(state, "execution_id", None)
            if str(execution_id or "").strip() == selected_execution_text:
                selected_state = state
                break
    if selected_state is None:
        selected_state = active_states[-1]

    status_text = str(getattr(selected_state, "status", "") or "").strip().lower()
    if status_text == ExecutionStatusValues.PENDING:
        return "queued"
    if status_text == ExecutionStatusValues.RUNNING:
        return "streaming"
    if status_text == ExecutionStatusValues.INTERRUPTED:
        return "interrupted" if runtime_residue else status_text
    if status_text:
        return status_text
    return "streaming"


def build_session_runtime_summary_fields(
    active_states: list[object],
    *,
    runtime_actionability: dict[str, Any] | None = None,
    runtime_residue: dict[str, Any] | None = None,
    pending_hitl_request: dict[str, Any] | None = None,
    selected_execution_id: UUID | str | None = None,
) -> dict[str, Any]:
    execution_ids, execution_sources, runtime_execution_source = build_runtime_execution_source_fields(
        active_states,
        selected_execution_id,
    )
    pending_input_count, pending_input_injections, pending_input_revision = build_runtime_pending_input_fields(
        active_states,
        selected_execution_id,
    )
    execution_status = derive_runtime_execution_status(
        active_states,
        runtime_actionability=runtime_actionability,
        runtime_residue=runtime_residue,
        selected_execution_id=selected_execution_id,
    )
    runtime_ai_instance_id = derive_runtime_ai_instance_id(
        active_states,
        selected_execution_id,
    )
    return {
        "execution_status": execution_status,
        "delivery_status": None,
        "target_ai_instance_id": runtime_ai_instance_id,
        "runtime_active_count": len(execution_ids),
        "runtime_active_execution_ids": execution_ids,
        "runtime_active_execution_sources": execution_sources,
        "runtime_execution_source": runtime_execution_source,
        "runtime_pending_input_count": pending_input_count,
        "runtime_pending_input_injections": pending_input_injections,
        "runtime_pending_input_revision": pending_input_revision,
        "runtime_pending_hitl_request": pending_hitl_request,
        "runtime_actionability": runtime_actionability,
        "runtime_residue": runtime_residue,
    }


async def _build_session_runtime_hitl_surfaces_batch(
    *,
    db: AsyncSession,
    session_ids: list[UUID | str],
    user_id: UUID | str | None,
) -> tuple[
    dict[str, dict[str, Any] | None],
    dict[str, dict[str, Any] | None],
]:
    user_uuid = _to_uuid(user_id)
    if not user_uuid:
        return {}, {}

    normalized_session_ids = [str(session_id).strip() for session_id in session_ids if str(session_id).strip()]
    if not normalized_session_ids:
        return {}, {}

    runtime_actionability = await build_session_live_hitl_actionability_batch(
        db,
        session_ids=normalized_session_ids,
        user_id=user_uuid,
    )
    runtime_residue = await build_session_hitl_residue_batch(
        db,
        session_ids=normalized_session_ids,
        user_id=user_uuid,
    )
    return runtime_actionability, runtime_residue


async def list_session_runtime_state_snapshot_payloads(
    *,
    db: AsyncSession,
    user_id: UUID | str | None,
    owner_profile_id: UUID | str | None = None,
    source: str = "state_events_connect_snapshot",
) -> list[dict[str, object]]:
    user_uuid = _to_uuid(user_id)
    if not user_uuid:
        return []

    reconciled_count = await execution_liveness_reconciliation.reconcile_stale_executions(
        db,
        user_id=user_uuid,
    )
    if reconciled_count:
        await db.commit()

    active_states = list(
        await crud_execution_state.get_active_executions(
            db,
            user_id=user_uuid,
        )
        or []
    )

    # Step 1: Collect session owners
    session_ids = {getattr(state, "session_id", None) for state in active_states if getattr(state, "session_id", None)}
    session_owners: dict[str, str] = {}
    if session_ids:
        result = await db.execute(
            select(ChatSession.session_id, ChatSession.ai_instance_id)
            .where(ChatSession.session_id.in_(session_ids))
        )
        for row in result:
            session_owners[str(row[0])] = str(row[1])

    grouped_by_session: dict[str, dict[str, object]] = {}
    active_states_by_session: dict[str, list[object]] = {}

    for state in active_states:
        session_id = getattr(state, "session_id", None)
        if session_id is None:
            continue
        session_key = str(session_id)
        
        # Determine the canonical owner of this session
        ai_instance_id = session_owners.get(session_key) or getattr(state, "ai_instance_id", None)
        
        if not _matches_owner_scope(ai_instance_id, owner_profile_id):
            continue

        active_states_by_session.setdefault(session_key, []).append(state)
        payload = grouped_by_session.get(session_key)
        if payload is None:
            owner_profile_text = str(ai_instance_id).strip() if ai_instance_id else ""
            payload = {
                "target": "sessions",
                "action": "updated",
                "session_id": session_key,
                "runtime_kind": SESSION_RUNTIME_KIND,
                "runtime_source": str(source or "execution_runtime").strip() or "execution_runtime",
                "execution_id": None,
                "owner_profile_id": owner_profile_text or None,
                "owner_id": owner_profile_text or None,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            grouped_by_session[session_key] = payload

        execution_id = getattr(state, "execution_id", None)
        if execution_id is not None:
            payload["execution_id"] = str(execution_id)

    runtime_actionability_by_session, runtime_residue_by_session = (
        await _build_session_runtime_hitl_surfaces_batch(
            db=db,
            session_ids=list(grouped_by_session.keys()),
            user_id=user_uuid,
        )
    )

    for session_key, payload in grouped_by_session.items():
        selected_execution_id = payload.get("execution_id")
        runtime_actionability = runtime_actionability_by_session.get(session_key)
        runtime_residue = runtime_residue_by_session.get(session_key)
        payload.update(
            build_session_runtime_summary_fields(
                active_states_by_session.get(session_key, []),
                runtime_actionability=runtime_actionability,
                runtime_residue=runtime_residue,
                selected_execution_id=selected_execution_id,
            )
        )

    return list(grouped_by_session.values())


async def publish_session_runtime_state_event_snapshot(
    *,
    db: AsyncSession,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    source: str,
    execution_id: UUID | str | None = None,
    owner_profile_id: UUID | str | None = None,
) -> None:
    """
    세션 실행 런타임(active execution) 상태를 전역 SSE(state-events)로 발행한다.

    계약:
    - event: state_update
    - data.target: sessions
    - data.runtime_kind: execution_runtime
    """
    user_uuid = _to_uuid(user_id)
    session_uuid = _to_uuid(session_id)
    if not user_uuid or not session_uuid:
        return
    owner_profile_text = str(owner_profile_id).strip() if owner_profile_id else ""

    try:
        session_factory = _get_async_session_local()
        async with session_factory() as isolated_db:
            # Determine canonical owner of the session to prevent identity projection contamination from workers
            result = await isolated_db.execute(
                select(ChatSession.ai_instance_id).where(ChatSession.session_id == session_uuid)
            )
            canonical_ai_instance_id = result.scalar_one_or_none()
            if canonical_ai_instance_id:
                owner_profile_text = str(canonical_ai_instance_id).strip()

            active_states = await _list_active_execution_states_for_session(
                db=isolated_db,
                session_id=session_uuid,
                user_id=user_uuid,
            )
            runtime_actionability = await build_session_live_hitl_actionability(
                isolated_db,
                session_id=session_uuid,
                user_id=user_uuid,
            )
            runtime_residue = await build_session_hitl_residue(
                isolated_db,
                session_id=session_uuid,
                user_id=user_uuid,
            )

        payload = {
            "target": "sessions",
            "action": "updated",
            "session_id": str(session_uuid),
            "runtime_kind": SESSION_RUNTIME_KIND,
            "runtime_source": str(source or "execution_runtime").strip() or "execution_runtime",
            "execution_id": str(execution_id) if execution_id else None,
            "owner_profile_id": owner_profile_text or None,
            "owner_id": owner_profile_text or None,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        payload.update(
            build_session_runtime_summary_fields(
                active_states,
                runtime_actionability=runtime_actionability,
                runtime_residue=runtime_residue,
                selected_execution_id=execution_id,
            )
        )
        event = {"event": EventType.STATE_UPDATE.value, "data": payload}
        channel = get_state_event_channel()
        if owner_profile_text:
            await channel.publish_scoped(
                user_id=str(user_uuid),
                owner_profile_id=owner_profile_text,
                event=event,
            )
        await channel.publish(str(user_uuid), event)
    except Exception as exc:
        logger.debug("[SessionRuntimeStateEvents] Failed to publish runtime snapshot: %s", exc)
