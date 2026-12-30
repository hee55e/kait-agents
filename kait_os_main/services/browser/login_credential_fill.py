"""AI-facing half of the login vault: fill a saved sign-in into the pinned browser.

The model asks by origin and receives only a verdict. The sealed row is opened inside this
process, typed by the recipient, and never returned, logged or journaled — so the AI can use
a saved sign-in without ever holding it. The stored row survives restart; use of it
requires a fresh execution lease and the exact Owner conversation browser.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import UUID

from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.services.browser.first_party_login import (
    RECIPIENT_DRIVE_BUDGET_SECONDS,
    FirstPartyLoginResult,
)
from kait_os_main.services.identity.login_credential_vault import (
    canonical_origin,
    has_saved,
    open_for_fill,
)
from kait_os_main.services.browser.session_login_recipient import (
    _drive, _eligible, _owned, _pinned_session, _script, browser_target,
)

# Fixed, read-only observation. Never return page text, fields, URLs or instructions.
_AUTH_GATE_PROBE = r"""
((expectedOrigin) => {
  if (location.origin !== expectedOrigin) return { changed: true };
  const visible = e => e.getClientRects().length && !e.disabled;
  const inputs = [...document.querySelectorAll('input')].filter(visible);
  const text = document.body?.innerText || '';
  const headings = [...document.querySelectorAll('h1,h2,h3,[role=heading]')].filter(visible)
    .map(e => e.innerText.trim());
  return {
    login: inputs.some(e => e.type === 'password'),
    gate: inputs.some(e => e.autocomplete === 'one-time-code') ||
      headings.some(t => /^(?:2단계 인증|two[- ](?:step|factor) (?:authentication|verification))/i.test(t)) ||
      /2단계 인증 알림 발송 완료|approve (?:this|your) sign[- ]in/i.test(text),
    expired: /이미 처리되었거나 만료된 요청|인증.{0,20}만료|인증.{0,20}시간.{0,10}초과|(?:verification|request|code) (?:has |is )?expired/i.test(text),
    rejected: /인증.{0,20}(거부|실패)|(?:verification|request) (?:was |has been )?denied|아이디 또는 비밀번호를 잘못 입력|incorrect (?:username|password)/i.test(text),
  };
})"""


async def observe_saved_login(*, origin: str, slot, target: dict) -> str:
    """Read the submitted target only; no vault access, navigation or resubmission."""
    from kait_os_main.core.viewport.manager import get_viewport_manager
    from kait_os_main.services.execution.owner_login_offer import OWNER_EPOCH, _current_owner_epoch, _scope

    # The runnable-slot epoch is not the Owner-intent epoch. Bind to the epoch
    # recorded on the source request, which survives a normal tool/turn return.
    from kait_os_main.core.orchestration.graph.execution.context_keys import REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY
    from sqlalchemy import select
    from kait_os_main.db_models.chat_session import ChatSession
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop

    async with AsyncSessionLocal() as db:
        source = await db.get(ExecutionState, slot.execution_id)
        scope = _scope(slot)
        if source is None or _scope(source) != scope or is_explicit_user_stop(source.error_info):
            return 'cancelled'
        epoch = ((source.input_data or {}).get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {}).get(OWNER_EPOCH)
        if (type(epoch) is not int or epoch != await _current_owner_epoch(db, **scope)
                or await db.scalar(select(ChatSession.session_id).filter_by(**scope)) is None):
            return 'cancelled'
    session = get_viewport_manager().sessions.get(target['session_id'])
    if session is None:
        return 'target_lost'
    pinned = {key: target[key] for key in ('target_id', 'target_generation')}
    scope = SimpleNamespace(slot=slot, origin=origin)
    if not _owned(session, scope, allow_loading=True):
        return 'target_lost'
    observation = await session.handle_action('get_state', pinned)
    if (observation.get('success') is not True or observation.get('discovery_observation_stale')
            or observation.get('background_target') or browser_target(session) != pinned):
        return 'target_lost'
    if session.get_state_snapshot().get('state', {}).get('is_loading'):
        return 'pending'
    if not _eligible(session, scope):
        # A redirect is a reason to resume observation, not proof of identity.
        return 'changed'
    probe = await _script(session, f'{_AUTH_GATE_PROBE}({json.dumps(origin)})', target=pinned)
    if not probe:
        return 'pending'
    if probe.get('expired') is True:
        return 'expired'
    if probe.get('rejected') is True:
        return 'rejected'
    if probe.get('gate') is True:
        return 'pending'
    return 'login_form' if probe.get('login') is True else 'changed'


async def fill_saved_login(*, origin: str, slot, submission: dict | None = None,
                           credential_id: UUID | None = None) -> str:
    """Fill the Owner's saved sign-in for exactly this origin. Never returns plaintext.

    Verdicts the caller must distinguish:
      ``no_saved_login``  nothing is stored — fall back to asking the Owner once.
      ``unavailable``     something *is* stored but no eligible browser session currently
                          shows that origin, so navigate there instead of re-asking.
      ``submitted``      credentials were typed and the form was submitted; verify separately.
      ``rejected``        the site itself refused the stored sign-in; the Owner must update it.
      ``filled_not_submitted``  credentials are in the form but its submit control was not
                          identifiable, so one press by the Owner finishes it.
      ``aborted``         transient (session lost, page stalled, master key mismatch).
    """
    from kait_os_main.services.execution.browser_login_input import login_scope_is_current

    canonical = canonical_origin(origin)
    if canonical is None or canonical != origin:
        return "invalid_request"
    if not await login_scope_is_current(slot):
        return "aborted"
    async with AsyncSessionLocal() as db:
        if not await has_saved(db, user_id=slot.user_id, origin=canonical):
            return "no_saved_login"
    scope = SimpleNamespace(slot=slot, origin=canonical)
    # The Owner's session showing the target origin. Several tabs on that origin are
    # ordinary, so one is chosen deterministically rather than refusing to pick.
    session = await _pinned_session(scope)
    if session is None:
        return "unavailable"
    target = browser_target(session)
    if not target:
        return "unavailable"
    # Do not even open the vault for an older Desktop that would silently ignore
    # the origin fence. Only an explicit supported target response authorizes use.
    observed = await session.handle_action('get_state', target)
    if observed.get('success') is not True:
        return 'unsupported'
    # The Desktop control plane advertises this capability; a build that cannot fill a
    # saved sign-in safely must not open the vault. A runtime that does not advertise it
    # (an AI-owned isolated browser) is fenced by the pinned origin below instead.
    if 'protected_credential_fill' in observed and (
            observed.get('protected_credential_fill') is not True
            or observed.get('discovery_observation_stale') or observed.get('background_target')):
        return 'unsupported'
    async with AsyncSessionLocal() as db:
        opened = await open_for_fill(db, user_id=slot.user_id, origin=canonical,
                                     credential_id=credential_id)
    if opened is None:
        # The row exists but cannot be opened (different master key, or revoked mid-flight).
        return "no_saved_login"
    identifier, password = opened

    async def current() -> bool:
        # Re-checked between every typing step, so a session that navigates away or dies
        # mid-drive stops the credential from being typed into an unrelated page.
        return await login_scope_is_current(slot) and _eligible(session, scope) and browser_target(session) == target

    try:
        if not await current():
            return "aborted"
        async with asyncio.timeout(RECIPIENT_DRIVE_BUDGET_SECONDS):
            verdict = await _drive(session, identifier, password, current, target=target, origin=canonical,
                                   return_after_submit=True)
    finally:
        identifier = password = ""
    if verdict is FirstPartyLoginResult.BROWSER_SUBMITTED:
        if submission is not None:
            submission.update(session_id=str(session.session_id), **target)
        return "submitted"
    if verdict is FirstPartyLoginResult.RETRY:
        # The site itself rejected the saved sign-in. The Owner now knows to update it.
        return "rejected"
    if verdict is FirstPartyLoginResult.SUBMIT_UNAVAILABLE:
        # The form is filled; the exact target is still needed to observe the Owner's
        # press and any approval that follows it.
        if submission is not None:
            submission.update(session_id=str(session.session_id), **target)
        return "filled_not_submitted"
    return "aborted"
