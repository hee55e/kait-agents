"""Personal session turn-start persistence helpers."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.execution.delegation_obligation import (
    mark_delegation_parent_completion_report_applied_for_user,
)

from kait_os_main.core.execution.long_input_policy import (
    require_within_long_input_hard_cap,
    resolve_long_input_candidate,
    resolve_long_input_externalization_policy,
    should_externalize_long_input,
)
from kait_os_main.schemas.conversation import ConversationTurnRequest

from kait_os_main.services.conversation.long_input_assets import (
    ConversationLongInputAdmissionPersistenceError,
    ConversationLongInputStorageVerificationError,
    stage_long_input_asset,
)

from ..core import resolve_personal_session_name


_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE = "worker_fact_terminal_parent_continuation"
_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY = "worker_fact_terminal_parent_continuation"


def _coerce_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _terminal_parent_worker_fact_ticket_for_durable_turn(
    *,
    request: ConversationTurnRequest,
    session_id: UUID,
    execution_id: str | None,
) -> UUID | None:
    """Resolve the worker ticket only for the exact admitted terminal continuation."""

    metadata = request.metadata if isinstance(request.metadata, dict) else None
    if not isinstance(metadata, dict):
        return None
    if str(metadata.get("source") or "").strip() != _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE:
        return None
    continuation = metadata.get(_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
    if not isinstance(continuation, dict):
        return None

    admitted_execution_id = _coerce_uuid(execution_id)
    continuation_execution_id = _coerce_uuid(
        continuation.get("continuation_execution_id") or continuation.get("execution_id")
    )
    if admitted_execution_id is None or continuation_execution_id != admitted_execution_id:
        return None

    parent_session_id = _coerce_uuid(continuation.get("parent_session_id"))
    if parent_session_id is not None and parent_session_id != session_id:
        return None

    worker_execution_id = _coerce_uuid(continuation.get("worker_execution_id"))
    ticket_id = _coerce_uuid(continuation.get("ticket_id"))
    if worker_execution_id is not None and ticket_id is not None and worker_execution_id != ticket_id:
        return None
    return worker_execution_id or ticket_id


def should_skip_turn_start(
    *,
    request: ConversationTurnRequest,
    user_uuid,
) -> bool:
    if request.world_session_id:
        return True
    if not user_uuid:
        return True
    return False


async def update_execution_session_id_if_present(
    *,
    db,
    execution_id: str | None,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    log: Any,
) -> None:
    if not execution_id:
        return
    try:
        from uuid import UUID as _UUID

        from kait_os_main.crud.execution import crud_execution_state

        execution_uuid = _UUID(str(execution_id))
        await crud_execution_state.update_execution_session_id(
            db,
            execution_uuid,
            session_id,
            expected_user_id=user_id,
            expected_ai_instance_id=ai_instance_id,
        )
    except ValueError:
        raise
    except Exception as ex:
        log.debug(f"[ConversationService] Failed to update execution session_id: {ex}")


async def persist_turn_start_for_personal_session(
    *,
    request: ConversationTurnRequest,
    session_id: UUID,
    user_uuid,
    ai_instance=None,
    db,
    get_personal_session,
    strip_parsed_attachment_metadata,
    execution_id: str | None,
    turn_id: str | None = None,
    executor_config: Any = None,
    make_default_session_name=None,
    log: Any,
    owner_input_admission: dict[str, Any] | None = None,
) -> dict[str, Any]:
    personal_session = await get_personal_session(session_id)

    session_name = resolve_personal_session_name(
        request=request,
        make_default_session_name=make_default_session_name,
    )

    await personal_session.upsert_session_metadata(
        ai_instance_id=request.ai_instance_id,
        session_name=session_name,
    )

    await update_execution_session_id_if_present(
        db=db,
        execution_id=execution_id,
        session_id=session_id,
        user_id=user_uuid,
        ai_instance_id=request.ai_instance_id,
        log=log,
    )

    policy = resolve_long_input_externalization_policy(executor_config)
    candidate = resolve_long_input_candidate(request)
    if candidate is not None:
        require_within_long_input_hard_cap(candidate, policy)
    externalize = (
        candidate is not None
        and should_externalize_long_input(candidate, policy)
    )

    repo = MessageRepository(db)
    source_message_id = uuid4()
    persisted_request = request
    staged = None
    try:
        if externalize and candidate is not None and source_message_id is not None:
            staged = await stage_long_input_asset(
                request=request,
                candidate=candidate,
                policy=policy,
                user_id=user_uuid,
                session_id=session_id,
                source_message_id=source_message_id,
                execution_id=execution_id,
                turn_id=turn_id,
            )
            persisted_request = staged.canonical_request

        persisted_metadata = strip_parsed_attachment_metadata(persisted_request.metadata)
        finalized_owner_input_attestation = None
        execution_state = None
        if owner_input_admission is not None:
            from kait_os_main.crud.execution import crud_execution_state
            from kait_os_main.core.common.message_actor import get_actor_metadata, with_actor_metadata
            from kait_os_main.core.orchestration.graph.execution.context_keys import (
                REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
            )
            from kait_os_main.services.execution.owner_input_attestation import (
                EXPECTED_ACTOR_KIND,
                EXPECTED_ACTOR_ORIGIN,
                EXPECTED_SOURCE,
                OWNER_INPUT_ATTESTATION_METADATA_KEY,
                OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
                finalize_owner_input_attestation,
            )

            execution_uuid = _coerce_uuid(execution_id)
            if execution_uuid is None:
                raise ValueError("Owner-input admission requires an execution_id")
            execution_state = await crud_execution_state.get_execution_state(db, execution_uuid)
            if execution_state is None:
                raise ValueError("Owner-input admission execution state does not exist")
            if execution_state.user_id != user_uuid:
                raise ValueError("Owner-input admission execution user_id mismatch")
            if execution_state.ai_instance_id != persisted_request.ai_instance_id:
                raise ValueError("Owner-input admission execution ai_instance_id mismatch")
            if execution_state.session_id != session_id:
                raise ValueError("Owner-input admission execution session_id mismatch")
            execution_input = execution_state.input_data if isinstance(execution_state.input_data, dict) else {}
            server_owned_state = execution_input.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
            if not isinstance(server_owned_state, dict):
                raise ValueError("Owner-input admission server-owned state is missing")
            persisted_provisional = server_owned_state.get(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
            if persisted_provisional != owner_input_admission:
                raise ValueError("Owner-input admission runtime copy does not match execution storage")

            actor_metadata = with_actor_metadata(
                persisted_metadata,
                sender_type="user",
                sender_id=user_uuid,
                ai_instance_id=persisted_request.ai_instance_id,
            )
            actor = get_actor_metadata(actor_metadata)
            if not isinstance(actor, dict):
                raise ValueError("Owner-input admission requires persisted actor metadata")
            if actor.get("kind") != EXPECTED_ACTOR_KIND or actor.get("origin") != EXPECTED_ACTOR_ORIGIN:
                raise ValueError("Owner-input admission actor is not an authenticated human Owner input")
            if str(actor.get("id") or "") != str(user_uuid) or str(actor.get("account_id") or "") != str(user_uuid):
                raise ValueError("Owner-input admission actor owner binding mismatch")
            source = str(actor_metadata.get("source") or execution_input.get("source") or "").strip()
            if source != EXPECTED_SOURCE:
                raise ValueError("Owner-input admission source is not human_input")

            finalized_owner_input_attestation = finalize_owner_input_attestation(
                persisted_provisional,
                execution_id=execution_uuid,
                message_id=source_message_id,
                session_id=session_id,
                user_id=user_uuid,
                ai_instance_id=persisted_request.ai_instance_id,
                canonical_content=persisted_request.user_message,
            )
            next_metadata = dict(persisted_metadata) if isinstance(persisted_metadata, dict) else {}
            next_metadata[OWNER_INPUT_ATTESTATION_METADATA_KEY] = finalized_owner_input_attestation
            persisted_metadata = next_metadata

        save_kwargs: dict[str, Any] = {
            "session_id": session_id,
            "sender_id": user_uuid,
            "content": persisted_request.user_message,
            "sender_type": "user",
            "ai_instance_id": persisted_request.ai_instance_id,
            "attachments": persisted_request.attachments,
            "metadata": persisted_metadata,
        }
        save_kwargs.update(
            message_id=source_message_id,
            rollback_on_error=False,
        )
        user_msg = await repo.save_message(**save_kwargs)
        if finalized_owner_input_attestation is not None and execution_state is not None:
            from kait_os_main.core.orchestration.graph.execution.context_keys import (
                REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
            )
            from kait_os_main.services.execution.owner_input_attestation import (
                OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
            )

            updated_input = dict(execution_state.input_data or {})
            updated_server_owned = dict(
                updated_input.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {}
            )
            persisted_current = updated_server_owned.get(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
            if isinstance(persisted_current, dict) and persisted_current.get("state") == "finalized":
                raise ValueError("Owner-input attestation is already finalized")
            updated_server_owned[OWNER_INPUT_ATTESTATION_PIPELINE_KEY] = (
                finalized_owner_input_attestation
            )
            updated_input[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = updated_server_owned
            execution_state.input_data = updated_input
            flag_modified(execution_state, "input_data")
            await db.flush()
        if staged is not None:
            db.add(staged.registry)
            await db.flush()
        await db.commit()
    except ConversationLongInputStorageVerificationError:
        raise
    except Exception as exc:
        if externalize:
            raise ConversationLongInputAdmissionPersistenceError(
                "Failed to durably commit the long-input registry and canonical user row"
            ) from exc
        raise

    worker_ticket_id = _terminal_parent_worker_fact_ticket_for_durable_turn(
        request=request,
        session_id=session_id,
        execution_id=execution_id,
    )
    if worker_ticket_id is not None:
        try:
            await mark_delegation_parent_completion_report_applied_for_user(
                db=db,
                ticket_id=worker_ticket_id,
                user_id=user_uuid,
                commit=True,
            )
        except Exception as exc:
            # Safe failure mode: the durable continuation row remains available to
            # model context while fetch/list projections keep the worker result unread.
            log.warning(
                "[ConversationService] Worker-fact applied marker persistence skipped: %s",
                exc,
            )

    log.info(f"[ConversationService] ✅ Turn start persisted: session={session_id}")
    receipt: dict[str, Any] = {
        "session_id": session_id,
        "message_id": user_msg.message_id,
    }
    user_message_timestamp = getattr(user_msg, "timestamp", None)
    if isinstance(user_message_timestamp, datetime):
        receipt["message_timestamp"] = user_message_timestamp.isoformat()
    if finalized_owner_input_attestation is not None:
        receipt["owner_input_attestation"] = finalized_owner_input_attestation
        # Only a newly committed, authenticated opening input can opt into a title.
        # Never offer a worker/continuation, world session, attachment or staged asset.
        if (
            session_name and not externalize and not request.world_session_id
            and request.input_type == "text" and not request.attachments
            and getattr(user_msg, "message_order", None) == 0
        ):
            try:
                from kait_os_main.core.common.content import extract_text
                from kait_os_main.core.execution.executor_config_access import get_executor_custom_settings
                from kait_os_main.schemas.user_executor_config import resolve_auxiliary_model_id

                if resolve_auxiliary_model_id(get_executor_custom_settings(executor_config), "session_title"):
                    from kait_os_main.services.execution.auxiliary_intelligence import schedule_session_title

                    schedule_session_title(
                        user_id=user_uuid, ai_instance_id=request.ai_instance_id, session_id=session_id,
                        message_id=user_msg.message_id, text=extract_text(request.user_message),
                        expected_name=session_name, executor_config=executor_config,
                    )
            except Exception as exc:
                # Even a broken optional import must not turn a committed turn into an admission failure.
                log.warning("[ConversationService] Optional title skipped (%s)", type(exc).__name__)
    if persisted_request is not request:
        receipt["canonical_request"] = persisted_request
    return receipt
