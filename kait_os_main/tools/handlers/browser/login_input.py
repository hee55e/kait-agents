"""Native model surface for requesting, never receiving, secure login input."""
from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

from kait_os_main.core.execution.tool_background_task_contract import build_tool_background_task_ack
from kait_os_main.core.runtime.service_ports import emit_tool_background_task_terminal_notification
from kait_os_main.services.execution.browser_login_input import issue_browser_login_input

logger = logging.getLogger(__name__)
_AUTH_OBSERVE_SECONDS = 600
_AUTH_POLL_SECONDS = 2
_AUTH_READ_SECONDS = 8
_AUTH_TASKS: set[asyncio.Task] = set()


async def _await_site_outcome(control, *, origin, slot, target) -> str:
    try:
        async with asyncio.timeout(_AUTH_OBSERVE_SECONDS):
            previous = None
            while True:
                try:
                    async with asyncio.timeout(_AUTH_READ_SECONDS):
                        status = await control.observe_saved(slot=slot, origin=origin, target=target)
                except Exception:
                    status = 'aborted'
                if status in {'cancelled', 'expired', 'rejected'}:
                    return status
                # A transitional page or a missed browser heartbeat must not end the wait.
                if status == previous and status in {'changed', 'target_lost', 'aborted'}:
                    return 'observation_lost' if status == 'aborted' else status
                previous = status
                await asyncio.sleep(_AUTH_POLL_SECONDS)
    except TimeoutError:
        return 'timed_out'


def _watch_submission(control, *, origin, slot, target, awaiting: str = 'submitted') -> dict | None:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    context = get_tool_execution_context()
    call_id = context.get('tool_call_id') or context.get('tool_use_id')
    if (not isinstance(call_id, str) or not call_id or not target
            or context.get('tool_name') not in (None, 'browser_login_input')):
        return None
    task_id = str(uuid4())
    wake_context = {'execution_id': str(slot.execution_id), 'tool_call_id': call_id}
    if awaiting == 'owner_press':
        # The form is filled but its submit control was not identifiable. The Owner's
        # press and any approval that follows are both ordinary steps of one sign-in,
        # so the same observer must already be running before we tell them to act.
        message = ('The saved sign-in is filled in but not submitted. Tell the Owner to press the '
                   "site's sign-in button; if the site then asks for approval, they complete it on "
                   'the site or their device. Do not ask for a chat reply or a code. The browser '
                   'observation will return automatically; verify the required protected page '
                   'before claiming success.')
    else:
        message = ('Sign-in was submitted, not verified. If the browser asks for approval, tell the Owner '
                   'to complete it on the site or their device; do not ask for a chat reply or code. '
                   'The browser observation will return automatically. Verify the required protected page '
                   'before claiming success, and do not submit the credentials again while waiting.')
    ack = build_tool_background_task_ack(
        tool_task_id=task_id, tool_name='browser_login_input', handle_field='auth_observation_id',
        message=message,
    )

    async def run():
        outcome = await _await_site_outcome(control, origin=origin, slot=slot, target=target)
        if outcome == 'cancelled':
            return  # Explicit stop or superseded Owner intent must not reopen the old task.
        try:
            await emit_tool_background_task_terminal_notification(
                task_snapshot={'tool_name': 'browser_login_input', 'tool_task_id': task_id,
                               'status': 'completed' if outcome == 'changed' else 'failed',
                               'action': 'observe_saved_sign_in',
                               'result_summary': {'outcome': outcome, 'authentication_verified': False}},
                tool_context=wake_context,
            )
        except Exception:
            logger.warning('Saved browser sign-in observation wake could not be delivered')

    # Expunge request ContextVars (including the credential-use lease) from the
    # read-only watcher. The immutable slot supplies identity, not new write authority.
    from contextvars import Context

    task = asyncio.create_task(run(), context=Context())
    _AUTH_TASKS.add(task)
    task.add_done_callback(_AUTH_TASKS.discard, context=Context())
    return {**ack, 'submission_status': 'submitted' if awaiting == 'submitted' else 'filled_not_submitted',
            'authentication_verified': False}


async def _register_protected_login(**scope):
    # This is a private recipient interface, not a browser command or generic HTTP tool.
    from kait_os_main.services.browser.owner_login import register_browser_login

    return await register_browser_login(**scope, detached=True)


async def _fill_from_vault(site_origin: str, credential_id: str | None = None) -> dict | None:
    """Use a saved sign-in instead of asking again. ``None`` means fall through to the card.

    This is the whole point of the vault: the Owner enters a sign-in once, and every later
    login for that exact origin is typed by the recipient without a card, a challenge, a TTL
    or an execution binding. The model still never sees the credential — only the verdict.

    ``credential_id`` names which saved account to use. Several accounts can share one origin,
    and filling whichever was used last signs in as the wrong person, so an unnamed choice
    among several returns the accounts instead of filling one.
    """
    from kait_os_main.services.browser.login_control import BrowserLoginControlPlane
    from kait_os_main.services.execution.session_runnable_slot import (
        get_bound_session_runnable_slot_receipt,
    )

    slot = get_bound_session_runnable_slot_receipt()
    if slot is None:
        return None
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.identity.login_credential_vault import (
        canonical_origin,
        describe_for_owner,
    )

    if canonical_origin(site_origin) != site_origin:
        return {"status": "invalid_request"}
    async with AsyncSessionLocal() as db:
        saved = [row for row in await describe_for_owner(db, user_id=slot.user_id)
                 if row["origin"] == site_origin]
    accounts = [{"credential_id": row["credential_id"], "identifier": row["identifier"],
                 "label": row["label"], "last_used_at": row["last_used_at"]} for row in saved]
    if credential_id is not None:
        if not any(row["credential_id"] == credential_id for row in saved):
            return {"status": "unknown_credential", "accounts": accounts}
    elif len(saved) > 1:
        return {"status": "account_choice_required", "accounts": accounts}
    try:
        control = BrowserLoginControlPlane()
        if credential_id is None:
            verdict, target = await control.fill_saved(origin=site_origin, slot=slot)
        else:
            verdict, target = await control.fill_saved(origin=site_origin, slot=slot,
                                                       credential_id=credential_id)
    except Exception:
        return {"status": "aborted"}
    if verdict == "submitted":
        return _watch_submission(control, origin=site_origin, slot=slot, target=target) or {
            "status": "submitted", "authentication_verified": False,
        }
    if verdict == "rejected":
        # The site refused the stored sign-in. Re-asking silently would hide that.
        return {"status": "rejected", "saved_login_rejected": True}
    if verdict == "unavailable":
        # A sign-in IS saved; the pinned browser simply is not showing that origin yet.
        # Navigate there and call again instead of asking the Owner for a known credential.
        return {"status": "navigate_required", "saved_login_available": True}
    if verdict == "filled_not_submitted":
        # The sign-in is in the form but its submit control was not identifiable, so the
        # Owner finishes it with one press. The observer must still be registered first:
        # without it the Owner's press and the approval that follows would complete with
        # nobody waking up (2026-12-03, observed live on Google sign-in).
        return _watch_submission(control, origin=site_origin, slot=slot, target=target,
                                 awaiting='owner_press') or {
            "status": "filled_not_submitted", "credentials_typed": True,
            "saved_login_available": True,
        }
    if verdict in ("aborted", "unsupported"):
        return {"status": verdict}
    return None if verdict == "no_saved_login" else {"status": "aborted"}


async def browser_login_input(site_origin: str, fields: list[str] | None = None,
                              credential_id: str | None = None) -> dict:
    """A saved sign-in, or the protected-recipient input path."""
    if fields is None:
        saved = await _fill_from_vault(site_origin, credential_id)
        return saved if saved is not None else {"status": "no_saved_login"}
    # Compatibility for historical tool-driven flows. New assistant replies
    # present their own card; specifying fields is never the saved-fill path.
    result = await issue_browser_login_input(
        site_origin=site_origin, fields=fields, register=_register_protected_login,
    )
    return result if isinstance(result, dict) else {"status": result}
