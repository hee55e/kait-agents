"""External messenger bridge conversation orchestration service."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    MESSENGER_DELIVERY_PIPELINE_KEY,
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
)
from kait_os_main.core.sessions.personal.session_binding import require_personal_session_binding
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.auth.crud_user import get_user
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.execution.execution_runner import run_execution
from kait_os_main.services.execution.session_continuation_admission import (
    lock_session_continuation_scope,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from ..contracts.models import ExternalMessageResult, ExternalStreamEventCallback
from ..execution.attachments import normalize_request_attachments
from ..runtime.session_store import (
    build_deterministic_messenger_session_id,
    resolve_messenger_session_no_commit,
)
from . import stream_result as _stream_result
from . import streaming as _streaming
from .stream_result import (
    _build_external_message_result,
    _build_timeout_recovery_result,
    _normalize_user_message,
    _StreamState,
)

_EXTERNAL_MESSENGER_PROCESS_IDENTITY = _streaming._EXTERNAL_MESSENGER_PROCESS_IDENTITY
_accumulate_stream_event = _stream_result._accumulate_stream_event
_collect_stream_events = _streaming.collect_stream_events
_parse_stream_event = _streaming._parse_stream_event
_run_external_execution_impl = _streaming.run_external_execution

logger = logging.getLogger(__name__)

async def process_external_message(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_message: UniversalContent,
    session_key: str,
    connector_instance_id: UUID | None = None,
    session_id_override: UUID | None = None,
    session_type: str = "personal",
    metadata: dict[str, Any] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    filter_params: dict[str, Any] | None = None,
    messenger_delivery_contract: dict[str, Any] | None = None,
    timeout_seconds: float = 120.0,
    on_stream_event: ExternalStreamEventCallback | None = None,
    return_result: bool = False,
    unit_of_work: Any | None = None,
) -> str | ExternalMessageResult:
    """Process one external turn through the durable execution lifecycle."""
    _validate_external_execution_request(session_type, connector_instance_id)
    unit_of_work = _resolve_external_unit_of_work(unit_of_work)

    if unit_of_work is not None:
        async with unit_of_work.open("external.execution_admission") as admission_db:
            session_id, execution_id = await _admit_external_execution(
                db=admission_db,
                ai_instance_id=ai_instance_id,
                connector_instance_id=connector_instance_id,
                session_key=session_key,
                session_id_override=session_id_override,
                user_message=user_message,
                metadata=metadata,
                attachments=attachments,
                filter_params=filter_params,
                messenger_delivery_contract=messenger_delivery_contract,
            )
            await admission_db.commit()
    else:
        session_id, execution_id = await _admit_external_execution(
            db=db,
            ai_instance_id=ai_instance_id,
            connector_instance_id=connector_instance_id,
            session_key=session_key,
            session_id_override=session_id_override,
            user_message=user_message,
            metadata=metadata,
            attachments=attachments,
            filter_params=filter_params,
            messenger_delivery_contract=messenger_delivery_contract,
        )
        await db.commit()

    state = _StreamState()
    runner_task: asyncio.Task[dict[str, Any]] | None = None

    try:
        runner_task = asyncio.create_task(
            _run_external_execution(
                execution_id=execution_id,
                state=state,
                on_stream_event=on_stream_event,
                idle_timeout_seconds=timeout_seconds,
            ),
            name=f"kait_external_execution_{execution_id}",
        )
        await runner_task
    except TimeoutError as exc:
        if runner_task is not None and not runner_task.done():
            runner_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await runner_task
        timeout_fallback = _build_timeout_recovery_result(state=state, session_id=session_id)
        if timeout_fallback is not None:
            logger.warning(
                "Messenger message idle-timeout recovered with partial stream result: %ss",
                timeout_seconds,
            )
            if return_result:
                return timeout_fallback
            return timeout_fallback.text

        logger.error("Messenger message processing timeout without stream progress: %ss", timeout_seconds)
        raise TimeoutError(f"AI response timeout after {timeout_seconds} seconds") from exc
    except asyncio.CancelledError:
        if runner_task is not None and not runner_task.done():
            runner_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await runner_task
        raise
    except Exception as exc:
        logger.error("Error processing messenger message: %s", exc, exc_info=True)
        raise RuntimeError(f"Failed to process message: {exc}") from exc

    result = _build_external_message_result(state=state, session_id=session_id)
    if return_result:
        return result
    return result.text


def _validate_external_execution_request(
    session_type: str,
    connector_instance_id: UUID | None,
) -> None:
    if str(session_type or "").strip().lower() != "personal":
        raise ValueError("External durable execution currently supports only personal sessions")
    if connector_instance_id is None:
        raise ValueError("External durable execution requires a trusted connector instance identity")


def _resolve_external_unit_of_work(unit_of_work: Any | None) -> Any | None:
    if unit_of_work is not None:
        return unit_of_work
    from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

    return get_orchestration_dependencies().unit_of_work


async def _admit_external_execution(
    *,
    db: AsyncSession,
    ai_instance_id: UUID,
    connector_instance_id: UUID,
    session_key: str,
    session_id_override: UUID | None,
    user_message: UniversalContent,
    metadata: dict[str, Any] | None,
    attachments: list[dict[str, Any]] | None,
    filter_params: dict[str, Any] | None,
    messenger_delivery_contract: dict[str, Any] | None,
) -> tuple[UUID, UUID]:
    """Atomically bind owner/session and create one external execution."""
    initial_owner = await _resolve_ai_owner(db, ai_instance_id)
    candidate_session_id = session_id_override or build_deterministic_messenger_session_id(
        user_id=initial_owner.user_id,
        ai_instance_id=ai_instance_id,
        connector_instance_id=connector_instance_id,
        session_key=session_key,
    )
    await lock_session_continuation_scope(
        db,
        user_id=initial_owner.user_id,
        session_id=candidate_session_id,
        ai_instance_id=ai_instance_id,
        allow_missing_session=session_id_override is None,
    )
    owner_user = await _resolve_ai_owner(db, ai_instance_id)
    if owner_user.user_id != initial_owner.user_id:
        raise ValueError("AI Instance ownership changed during external execution admission")

    session = await resolve_messenger_session_no_commit(
        db,
        user_id=owner_user.user_id,
        ai_instance_id=ai_instance_id,
        connector_instance_id=connector_instance_id,
        session_key=session_key,
        candidate_session_id=session_id_override,
    )
    session_id = session.session_id
    await require_personal_session_binding(
        db,
        session_id=session_id,
        user_id=owner_user.user_id,
        ai_instance_id=ai_instance_id,
    )
    request = build_external_conversation_request(
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        user_message=user_message,
        metadata=metadata,
        attachments=attachments,
        filter_params=filter_params,
        session_key=session_key,
        owner_user_id=owner_user.user_id,
    )
    execution_id = await _create_external_execution(
        db=db,
        owner_user_id=owner_user.user_id,
        request=request,
        messenger_delivery_contract=messenger_delivery_contract,
    )
    return session_id, execution_id


async def _create_external_execution(
    *,
    db: AsyncSession,
    owner_user_id: UUID,
    request: ConversationTurnRequest,
    messenger_delivery_contract: dict[str, Any] | None,
) -> UUID:
    execution_id = uuid4()
    input_data: dict[str, Any] = {
        "source": "messenger_bridge",
        "ai_instance_id": str(request.ai_instance_id),
        "session_id": str(request.session_id) if request.session_id else None,
        "user_message": request.user_message,
        "input_type": request.input_type,
        "attachments": [
            attachment.model_dump(exclude_none=True) if hasattr(attachment, "model_dump") else attachment
            for attachment in (request.attachments or [])
        ] or None,
        "world_session_id": str(request.world_session_id) if request.world_session_id else None,
        "metadata": clone_json_value(request.metadata) if isinstance(request.metadata, dict) else request.metadata,
        "filter_params": (
            clone_json_value(request.filter_params)
            if isinstance(request.filter_params, dict)
            else request.filter_params
        ),
        "start_node_id": request.start_node_id,
        "interrupt_mode": "cancel",
    }
    if isinstance(messenger_delivery_contract, dict):
        input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = {
            MESSENGER_DELIVERY_PIPELINE_KEY: clone_json_value(messenger_delivery_contract),
        }

    await crud_execution_state.create_execution_state(
        db=db,
        execution_id=execution_id,
        session_id=request.session_id,
        ai_instance_id=request.ai_instance_id,
        user_id=owner_user_id,
        input_data=input_data,
    )
    return execution_id


async def _run_external_execution(
    *,
    execution_id: UUID,
    state: _StreamState,
    on_stream_event: ExternalStreamEventCallback | None,
    idle_timeout_seconds: float,
) -> dict[str, Any]:
    return await _run_external_execution_impl(
        execution_id=execution_id,
        state=state,
        on_stream_event=on_stream_event,
        idle_timeout_seconds=idle_timeout_seconds,
        execution_runner=run_execution,
    )


async def _resolve_ai_owner(db: AsyncSession, ai_instance_id: UUID):
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise ValueError(f"AI Instance not found: {ai_instance_id}")

    owner_user = await get_user(db, ai_instance.user_id)
    if not owner_user:
        raise ValueError(f"AI Instance owner not found: {ai_instance.user_id}")

    return owner_user


def build_external_conversation_request(
    *,
    ai_instance_id: UUID,
    session_id: UUID,
    user_message: UniversalContent,
    metadata: dict[str, Any] | None,
    attachments: list[dict[str, Any]] | None,
    filter_params: dict[str, Any] | None = None,
    session_key: str,
    owner_user_id: UUID | str | None = None,
) -> ConversationTurnRequest:
    normalized_user_message = _normalize_user_message(user_message)
    normalized_attachments = normalize_request_attachments(attachments)
    messenger_filter_params: dict[str, Any] = {
        "source": "messenger_bridge",
        # External channels must not bypass tool approval by default. Any future
        # trusted-channel exception needs a separately verified policy owner.
        "messenger_bridge_auto_approve_hitl": False,
    }
    channel_id = (metadata or {}).get("channel_id")
    if channel_id:
        messenger_filter_params["messenger_bridge_channel_id"] = str(channel_id)
    _merge_external_filter_params_in_place(messenger_filter_params, filter_params)

    merged_metadata = {
        **(metadata or {}),
        "source": "messenger_bridge",
        "session_key": session_key,
    }
    _inject_external_user_actor_in_place(merged_metadata)
    if owner_user_id not in (None, ""):
        merged_metadata["user_id"] = str(owner_user_id)

    return ConversationTurnRequest(
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        user_message=normalized_user_message,
        attachments=normalized_attachments or None,
        metadata=merged_metadata,
        filter_params=messenger_filter_params,
    )


def _merge_external_filter_params_in_place(
    base_filter_params: dict[str, Any],
    extra_filter_params: dict[str, Any] | None,
) -> None:
    if not isinstance(extra_filter_params, dict):
        return

    protected_keys = {
        "source",
        "messenger_bridge_auto_approve_hitl",
        "messenger_bridge_channel_id",
        "messenger_delivery",
    }
    for raw_key, raw_value in extra_filter_params.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if not key or key in protected_keys:
            continue
        if raw_value is None:
            continue
        base_filter_params[key] = raw_value


def _inject_external_user_actor_in_place(metadata: dict[str, Any]) -> None:
    """External ingress SSOT: messenger bridge user is `external_user`."""
    external_user_id = coerce_optional_text(metadata.get("user_id"))
    if not external_user_id:
        return

    platform = (coerce_optional_text(metadata.get("platform")) or "").lower()
    actor_id = f"{platform}:{external_user_id}" if platform else external_user_id
    actor: dict[str, str] = {
        "kind": "external_user",
        "id": actor_id,
        "account_id": actor_id,
        "origin": "human_input",
    }
    actor_name = coerce_optional_text(metadata.get("display_name")) or coerce_optional_text(
        metadata.get("username")
    )
    if actor_name:
        actor["name"] = actor_name
    metadata["actor"] = actor


__all__ = ["build_external_conversation_request", "process_external_message"]
