"""First-party issuer for in-chat login input. No credentials cross this module."""
from __future__ import annotations

import asyncio
from uuid import uuid4

from sqlalchemy import select

from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.browser_auth_wait import BrowserAuthPrompt, BrowserAuthVerificationRequired
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.browser.owner_login import BrowserLoginHandle
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.execution_lease import lock_execution_state_for_owned_lease
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.process_identity import get_bound_execution_process_identity
from kait_os_main.services.execution.restart_recovery_classification import EXPLICIT_STOP_REQUESTED_EVENT_TYPE
from kait_os_main.services.execution.session_runnable_slot import (
    bind_session_runnable_slot_receipt,
    get_bound_session_runnable_slot_receipt,
    reset_session_runnable_slot_receipt,
)

LOGIN_FIELDS = ("identifier", "password")
LOGIN_WAIT_SECONDS = 180


async def login_scope_is_current(slot) -> bool:
    # The API has no worker ContextVar. Reconstruct only from the internal immutable
    # admission record and use the same lease/slot matcher as the worker.
    token = bind_session_runnable_slot_receipt(slot)
    try:
        return await _check_live_session(slot)
    finally:
        reset_session_runnable_slot_receipt(token)


async def _owns_live_session(slot, identity) -> bool:
    return (slot.lease_owner == identity.lease_owner and slot.process_generation == identity.process_generation
            and await login_scope_is_current(slot))


async def _check_live_session(slot) -> bool:
    # Same lease + slot epoch that authorized the tool, not a caller-supplied user/session.
    async with SQLAlchemyOrchestrationUnitOfWork().open("execution.browser_login_input.scope") as db:
        state = await lock_execution_state_for_owned_lease(
            db, execution_id=slot.execution_id, lease_owner=slot.lease_owner,
            process_generation=slot.process_generation,
        )
        if (state is None or state.user_id != slot.user_id or state.session_id != slot.session_id
                or state.ai_instance_id != slot.ai_instance_id):
            return False
        if await db.scalar(select(ChatSession.session_id).where(
            ChatSession.session_id == slot.session_id, ChatSession.user_id == slot.user_id,
            ChatSession.ai_instance_id == slot.ai_instance_id,
        )) is None:
            return False
        journal = ExecutionEventJournal
        stop = await db.scalar(select(journal.seq).where(
            journal.execution_id == slot.execution_id,
            journal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
        ).limit(1))
        return stop is None


async def issue_browser_login_input(*, site_origin: str, fields: list[str], register) -> str | dict:
    """Offer detached input only after protected recipient admission and durable commit."""
    if type(fields) is not list or tuple(fields) != LOGIN_FIELDS:
        return "invalid_request"
    request_id, challenge_id = uuid4(), uuid4()
    prompt = BrowserAuthPrompt(challenge_id, site_origin, kind="login")
    try:
        prompt.metadata()
    except BrowserAuthVerificationRequired:
        return "invalid_request"
    slot = get_bound_session_runnable_slot_receipt()
    identity = get_bound_execution_process_identity()
    if (
        slot is None or identity is None or slot.lease_owner != identity.lease_owner
        or slot.process_generation != identity.process_generation
    ):
        return "unavailable"
    handle: BrowserLoginHandle | None = None
    published_card: dict | None = None
    submitted = detached = False
    try:
        async with asyncio.timeout(LOGIN_WAIT_SECONDS):
            if not await _owns_live_session(slot, identity):
                return "unavailable"
            handle = await register(
                challenge_id=challenge_id, request_id=request_id, origin=site_origin, slot=slot,
            )
            if not await _owns_live_session(slot, identity):
                return "unavailable"
            if handle is None:
                return "unavailable"
            if isinstance(handle, BrowserLoginHandle) and handle.detached_scope is not None:
                from kait_os_main.services.execution.owner_login_offer import commit_protected_offer

                scope = handle.detached_scope
                if (scope.slot, scope.request_id, scope.challenge_id, scope.origin) != (slot, request_id, challenge_id, site_origin):
                    return "unavailable"
                offer = await commit_protected_offer(scope)
                if offer is None:
                    return "unavailable"
                detached = True
                return {"status": "offered", "request_id": str(offer.request_id)}
            data = prompt.live_login_data(
                request_id=request_id, execution_id=slot.execution_id, session_id=slot.session_id,
            )
            # Existing Owner-admitted execution channel; never emit a group/chat message or ASK capability.
            async with get_event_bus() as bus:
                await bus.publish(str(slot.execution_id), {"event": EventType.HITL_REQUEST.value, "data": data})
            published_card = data
            status = await handle.wait_status()
            # Even if the recipient can verify login, the tool's action is only protected input submission.
            submitted = status == "verified" and await _owns_live_session(slot, identity)
            return "submitted" if submitted else "aborted"
    except Exception:
        return "aborted"
    finally:
        if handle is not None and not detached:
            try:
                async with asyncio.timeout(2.0):
                    await handle.abort()
            except Exception:
                pass  # Recipient independently expires and rechecks current authority.
        if published_card is not None and not submitted:
            # Live disarm only; this is not a durable approval transition. The
            # key and submit endpoints remain the authority if SSE is lost.
            try:
                async with asyncio.timeout(2.0), get_event_bus() as bus:
                    await bus.publish(str(slot.execution_id), {
                        "event": EventType.HITL_REQUEST.value,
                        "data": {**published_card, "status": "cancelled"},
                    })
            except Exception:
                pass

