"""Source-owned first-party credential recipient for the Owner conversation browser.

One attempt owns one RSA key and one credential plaintext. The recipient drives
the exact Owner-visible browser session that already shows the target origin and
returns only a transition verdict. No credential, key, page text or cookie ever
reaches the coordinator, the model, a journal, or a log.

Contract (see ``first_party_login.FirstPartyLoginRecipient``):
  prepare  pins a fresh key to the full immutable scope and the exact session
  key      exposes only the public half
  submit   fences, decrypts once, drives the sign-in, and reports the transition
  abort    discards private state

This generic recipient makes no site-authentication claim. A disappearing form
is only a submission; MFA, rejection, and success are distinct outcomes.
"""
from __future__ import annotations

import asyncio
import json
from base64 import b64decode, b64encode
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .first_party_login import (
    RECIPIENT_DRIVE_BUDGET_SECONDS,
    FirstPartyLoginResult,
    LoginEnvelope,
)
from .login_challenge import LOGIN_TTL_SECONDS, LoginRecipientKind, LoginScope

RECIPIENT_ID = "kait-conversation-browser-v1"
_OAEP = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
_SETTLE_POLLS = 24
_SETTLE_SECONDS = 0.5

# Locate the identifier and password controls once and keep the element handles on
# the page object. The credential itself is never placed in a script string.
_LOCATE = """
(() => {
  const visible = el => !!el && el.getClientRects().length > 0 && !el.disabled && !el.readOnly;
  const inputs = [...document.querySelectorAll('input')].filter(visible);
  const pw = inputs.find(el => (el.type || '').toLowerCase() === 'password');
  const candidates = inputs.filter(el => el !== pw && ['', 'text', 'email', 'tel'].includes((el.type || 'text').toLowerCase()));
  const id = candidates.find(el => /user|email|login|account|ident|아이디|이메일/i.test(
    [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label')].join(' '))) || candidates[0];
  window.__kaitLogin = { id: id || null, pw: pw || null };
  if (id) { id.focus(); if (id.select) id.select(); }
  return { id: !!id, pw: !!pw };
})()
"""

_FOCUS_PASSWORD = """
(() => {
  const v = window.__kaitLogin || {};
  if (!v.pw) return { ok: false };
  v.pw.focus();
  if (v.pw.select) v.pw.select();
  return { ok: true };
})()
"""

# Both stages use the same resolver; the stage determines the field and labels.
# The only side effect is one activation, never a speculative click or fallback.
_SUBMIT_STEP = r"""
((identifierStep) => {
  const v = window.__kaitLogin || {};
  const field = identifierStep ? v.id : v.pw;
  if (!field?.isConnected || field.ownerDocument !== document) {
    return { ok: false, reason: identifierStep ? 'no_identifier_field' : 'no_password_field' };
  }
  // Consume this locate result before dispatch: synchronous handlers may change the DOM.
  window.__kaitLogin = null;
  const available = el => !el.closest('[inert], [aria-hidden="true"], [aria-disabled="true"]')
    && !el.matches(':disabled') && el.getClientRects().length > 0
    && el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  if (!available(field) || field.readOnly) return { ok: false, reason: 'stale_field' };

  const form = field.form;
  const group = form || field.closest('[role="form"]') || field.parentElement;
  if (!group || group === document.body || group === document.documentElement) {
    return { ok: false, reason: 'no_submit' };
  }
  const label = el => {
    const refs = (el.getAttribute('aria-labelledby') || '').trim().split(/\s+/);
    const referenced = refs.map(id => document.getElementById(id)?.textContent || '').join(' ').trim();
    const text = referenced || el.getAttribute('aria-label')?.trim()
      || (el instanceof HTMLInputElement ? el.value || el.alt : el.innerText);
    return (text || '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
  };
  const login = /^(log ?in|sign ?in|로그인)$/;
  const advance = /^(next|continue|다음|계속)$/;
  const selector = 'button, input[type="submit"], input[type="image"], input[type="button"], [role="button"]';
  const candidates = [...document.querySelectorAll(selector)].flatMap(el => {
    if (!available(el) || el.parentElement?.closest(selector)) return [];
    if (el.form) {
      if (el.form !== form) return [];
    } else if (!group.contains(el)
               || el.closest('form, [role="form"]') !== field.closest('form, [role="form"]')) {
      return [];
    }
    const isButton = el instanceof HTMLButtonElement;
    const isInput = el instanceof HTMLInputElement;
    if (el.matches('a[href], [popovertarget], [command], [commandfor]')) return [];
    const native = el.form === form && !!form && ((isButton && el.type === 'submit')
      || (isInput && ['submit', 'image'].includes(el.type)));
    const custom = isButton || isInput ? el.type === 'button'
      : el.getAttribute('role') === 'button' && el instanceof HTMLElement;
    const name = label(el);
    const isLogin = login.test(name);
    const isAdvance = advance.test(name);
    // A password step often labels its real submit control "다음"/"Next" rather than
    // "로그인" (Google does). Accept that label for a *native* submit button only: a
    // custom type=button labelled "Next" in the password stage is a wizard step, not
    // this form's submit, and activating it would be a guess.
    const explicit = isLogin || (isAdvance && (native || identifierStep));
    const generic = name === 'submit' || (!name && isInput && el.type === 'submit' && !el.hasAttribute('value'));
    if ((native && (explicit || generic)) || (custom && explicit)) {
      // The same form can also carry an alternate-method button, so rank the label
      // this stage expects and refuse only a genuine tie.
      return [{ el, native, rank: (identifierStep ? isAdvance : isLogin) ? 2 : 1 }];
    }
    return [];
  });
  const best = candidates.reduce((top, c) => Math.max(top, c.rank), 0);
  const chosen = candidates.filter(c => c.rank === best);
  if (chosen.length !== 1) {
    return { ok: false, reason: chosen.length ? 'ambiguous_submit' : 'no_submit' };
  }
  const [{ el, native }] = chosen;
  if (native) {
    HTMLFormElement.prototype.requestSubmit.call(form, el);
    return { ok: true, via: 'requestSubmit' };
  }
  el.click();
  return { ok: true, via: 'click' };
})(__IDENTIFIER_STEP__)
"""
_SUBMIT = _SUBMIT_STEP.replace('__IDENTIFIER_STEP__', 'false')
_SUBMIT_IDENTIFIER = _SUBMIT_STEP.replace('__IDENTIFIER_STEP__', 'true')

_PROBE = """
(() => {
  const visible = el => !!el && el.getClientRects().length > 0 && !el.disabled;
  const inputs = [...document.querySelectorAll('input')].filter(visible);
  const passwordFields = inputs.filter(el => (el.type || '').toLowerCase() === 'password').length;
  const identifierFields = inputs.filter(
    el => ['', 'text', 'email', 'tel'].includes((el.type || 'text').toLowerCase()),
  ).length;
  const text = ((document.body && document.body.innerText) || '').toLowerCase();
  const signedIn = /log\\s?out|sign\\s?out|로그아웃|마이\\s?페이지|my account|my page|dashboard|profile/.test(text);
  return { password_fields: passwordFields, identifier_fields: identifierFields,
           signed_in_hint: signedIn, url: location.href };
})()
"""


@dataclass(slots=True)
class _Attempt:
    scope: LoginScope
    key: rsa.RSAPrivateKey = field(repr=False)
    expiry: asyncio.TimerHandle | None = field(default=None, repr=False)


def _aad(scope: LoginScope) -> bytes:
    # Must match ``sealBrowserLogin``: JSON.stringify without extra whitespace.
    return json.dumps(
        ["kait-browser-login-v1", str(scope.challenge_id), scope.origin], separators=(",", ":"),
    ).encode()


def _open(attempt: _Attempt, envelope: LoginEnvelope) -> tuple[str, str] | None:
    try:
        raw_key = attempt.key.decrypt(b64decode(envelope["wrapped_key"]), _OAEP)
        clear = AESGCM(raw_key).decrypt(
            b64decode(envelope["iv"]), b64decode(envelope["ciphertext"]), _aad(attempt.scope),
        )
        value = json.loads(clear)
        identifier, password = value["identifier"], value["password"]
        if type(identifier) is not str or type(password) is not str:
            return None
        if not 0 < len(identifier) <= 512 or not 0 < len(password) <= 1024:
            return None
        return identifier, password
    except Exception:
        # A malformed or misdirected envelope is terminal, never a retry prompt.
        return None


def _owned(session: Any, scope: LoginScope, *, allow_loading: bool = False) -> bool:
    """Same Owner/AI session, still live. Origin is checked separately.

    The vault is a store; a browser is a consumer. Which runtime carries the typed
    characters - the Owner's visible tab or an AI-owned isolated one - is not an
    identity question, so both are admitted. What matters is that the session belongs
    to this Owner and this AI, and that it is showing the credential's origin.
    """
    from kait_os_main.core.viewport.slots.browser_use.session import BrowserUseViewportSession
    from kait_os_main.core.viewport.slots.chromium_browser.session import ChromiumBrowserViewportSession

    if not isinstance(session, (ChromiumBrowserViewportSession, BrowserUseViewportSession)):
        return False
    if (str(session.user_id) != str(scope.slot.user_id)
            or str(session.bound_ai_id) != str(scope.slot.ai_instance_id)):
        return False
    # A tab the Owner opened, or one a restart restored, carries no conversation
    # binding. Requiring it to prove which conversation created it is a check a person
    # never faces, and it made the saved sign-in unreachable in exactly the tab the
    # Owner was looking at (2026-12-02: every restart turned the vault path into
    # navigate_required). A tab explicitly bound to a *different* conversation stays
    # refused, so one conversation still cannot reach into another's browser; an
    # unbound tab is eligible, and _pinned_session refuses to pick between several.
    bound = getattr(session, "browser_workspace_id", None)
    if bound is not None and str(bound) != str(scope.slot.session_id):
        return False
    snapshot = session.get_state_snapshot()
    state = snapshot.get("state", {})
    return (snapshot.get("status") == "running" and bool(state.get("connected"))
            and (allow_loading or not state.get("is_loading")))


def _eligible(session: Any, scope: LoginScope) -> bool:
    if not _owned(session, scope):
        return False
    url = urlsplit(session.get_state_snapshot().get("state", {}).get("current_url") or "")
    if url.scheme != "https" or url.username is not None or url.password is not None:
        return False
    return f"{url.scheme}://{url.netloc}" == scope.origin


async def _pinned_session(scope: LoginScope) -> Any | None:
    """The Owner's session showing the target origin, chosen deterministically.

    Several tabs on the same origin are ordinary - a person opens two login pages and
    types into either one. Refusing whenever more than one was eligible turned that into
    navigate_required, which reads as "go log in first" while the Owner is already looking
    at the form (2026-12-02). Every candidate already passed the origin fence, so picking
    one cannot send the credential to a different site; a tab bound to this conversation
    wins, then the most recently used.
    """
    from kait_os_main.core.viewport.manager import get_viewport_manager

    eligible = []
    for session in tuple(get_viewport_manager().sessions.values()):
        if not _owned(session, scope):
            continue
        # Refresh instead of trusting cached selected-tab state.
        state = await session.handle_action("get_state", {})
        if state.get("success") and _eligible(session, scope):
            eligible.append(session)
    if not eligible:
        return None
    if len(eligible) == 1:
        return eligible[0]
    return max(eligible, key=lambda s: (
        str(getattr(s, "browser_workspace_id", None) or "") == str(scope.slot.session_id),
        _last_activity(s),
    ))


def _last_activity(session: Any) -> str:
    """Sort key for preference only; an unknown timestamp simply loses to a known one."""
    try:
        state = session.get_state_snapshot().get("state", {})
        return str(state.get("last_activity_at") or state.get("updated_at") or "")
    except Exception:
        return ""


def browser_target(session) -> dict:
    state = session.get_state_snapshot().get('state', {})
    target_id, generation = state.get('current_target_id'), state.get('target_generation')
    if not target_id:
        return {}
    # A Browser-Use viewport names its focused target but publishes no generation.
    if type(generation) is int and generation > 0:
        return {'target_id': target_id, 'target_generation': generation}
    return {'target_id': target_id}


async def _script(session: Any, script: str, *, target: dict | None = None) -> dict | None:
    controller = getattr(session, "_controller", None)
    if controller is None or not getattr(controller, "is_connected", False):
        await session.handle_action("get_state", {})
        controller = getattr(session, "_controller", None)
    if controller is None or not getattr(controller, "is_connected", False):
        # A Browser-Use viewport has no controller; it evaluates in its own page.
        try:
            result = await session.handle_action('eval', {'js': script})
        except Exception:
            return None
        if not isinstance(result, dict) or not result.get("success"):
            return None
        value = result.get("result")
        return value if isinstance(value, dict) else None
    try:
        result = await (session.handle_action('execute', {**target, 'script': script})
                        if target else controller.execute_script(script))
    except Exception:
        return None
    if not result.get("success"):
        return None
    value = result.get("result")
    return value if isinstance(value, dict) else None


# Lengths only: the verification below never reads a credential value back.
_FIELD_STATE = """
(() => {
  const visible = el => !!el && el.getClientRects().length > 0 && !el.disabled;
  const inputs = [...document.querySelectorAll('input')].filter(visible);
  const pw = inputs.find(el => (el.type || '').toLowerCase() === 'password');
  const candidates = inputs.filter(el => el !== pw && ['', 'text', 'email', 'tel'].includes((el.type || 'text').toLowerCase()));
  const id = candidates.find(el => /user|email|login|account|ident|아이디|이메일/i.test(
    [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label')].join(' '))) || candidates[0];
  return {
    id_len: id ? String(id.value || '').length : -1,
    pw_len: pw ? String(pw.value || '').length : -1,
    id_max: id && id.maxLength > 0 ? id.maxLength : 0,
    pw_max: pw && pw.maxLength > 0 ? pw.maxLength : 0,
  };
})()
"""


# A saved sign-in is typed the way a person types it: one key press per character, into the
# field that already holds focus. insertText stays a valid fallback for a runtime that cannot
# dispatch keys, so both answers are accepted - the fence is the pinned target and origin,
# never the input mechanism.
_CREDENTIAL_TYPING_ROUTE = 'key_events'
_CREDENTIAL_TYPE_METHODS = frozenset({'protected_insertText', 'cdp.Input.dispatchKeyEvent', 'sendInputEvent'})


async def _entered(session: Any, field: str, expected: int, *, target: dict | None = None) -> bool | None:
    """Did the characters actually land? Reads the field's length, never its value.

    ``None`` means the field itself is gone: there is nothing to verify and nothing that
    could safely receive a retry, so the caller must not type again.
    """
    state = await _script(session, _FIELD_STATE, target=target)
    if not isinstance(state, dict):
        return None
    length = state.get('id_len' if field == 'id' else 'pw_len')
    limit = state.get('id_max' if field == 'id' else 'pw_max')
    if not isinstance(length, int) or length < 0:
        return None
    if length <= 0:
        return False
    if length == expected:
        return True
    # A site that truncates to maxlength still received the credential.
    return isinstance(limit, int) and limit > 0 and length == min(expected, limit)


async def _type(session: Any, value: str, *, field: str | None = None, target: dict | None = None, origin: str | None = None) -> bool:
    """Type one credential field, then prove the characters landed.

    A runtime reports success for a key dispatch it never delivered, so the answer alone
    is not evidence (2026-12-02: submitted, both fields empty). When the caller names the
    field, its length is read back and a route that typed nothing is replaced by one
    native insert. ``field`` stays optional because a caller that does not say which
    field it is typing into has nothing to verify against.
    """
    expected = len(value)
    async def attempt(route: str | None) -> dict[str, Any] | None:
        params: dict[str, Any] = {'text': value}
        if target and origin:
            params.update(target, kait_credential_origin=origin)
            if route:
                params['route'] = route
        try:
            result = await session.handle_action('type', params)
        except Exception:
            return None
        return result if isinstance(result, dict) else None

    if not (target and origin):
        result = await attempt(None)
        return bool(result and result.get('success'))
    result = await attempt(_CREDENTIAL_TYPING_ROUTE)
    if result is None:
        # The call raised: whether anything was typed is unknown, so never type again.
        return False
    if result.get('success'):
        # A runtime that names its input mechanism must name one we trust. A runtime that
        # does not name one (Browser-Use types through CDP insertText) is judged by the
        # effect below instead: the fence is the pinned origin, not the mechanism.
        method = result.get('method')
        if method is not None and method not in _CREDENTIAL_TYPE_METHODS:
            return False
        if field is None:
            return True
        landed = await _entered(session, field, expected, target=target)
        if landed:
            return True
        if landed is None:
            # The field is gone, so a retry could write the credential somewhere else.
            return False
        # Reported success with the field still empty: select it again (insertText writes
        # at the caret, so appending would corrupt the credential) and insert once.
        await _script(session, _LOCATE if field == 'id' else _FOCUS_PASSWORD, target=target)
        retried = await attempt(None)
        return bool(retried and retried.get('success')
                    and retried.get('method') in _CREDENTIAL_TYPE_METHODS
                    and await _entered(session, field, expected, target=target))
    if result.get('side_effect_started') is not False:
        # A failure that may have typed something must not be retried either.
        return False
    # A Desktop that predates key-event credentials rejects the route before typing
    # anything (side_effect_started False), so this retry cannot type the credential twice.
    fallback = await attempt(None)
    if not (fallback and fallback.get('success') and fallback.get('method') in _CREDENTIAL_TYPE_METHODS):
        return False
    return field is None or bool(await _entered(session, field, expected, target=target))


async def _await_password(session: Any, current, *, target: dict | None = None) -> bool:
    """Wait for the identifier step to reveal the password step."""
    for _ in range(_SETTLE_POLLS):
        await asyncio.sleep(_SETTLE_SECONDS)
        if not await current():
            return False
        probe = await _script(session, _PROBE, target=target)
        if probe is not None and probe.get("password_fields", 0) >= 1:
            return True
    return False


async def _drive(session: Any, identifier: str, password: str, current, *, target: dict | None = None, origin: str | None = None,
                 return_after_submit: bool = False) -> FirstPartyLoginResult:
    before = await _script(session, _PROBE, target=target)
    if before is None:
        return FirstPartyLoginResult.ABORTED
    identifier_submitted = False
    if before.get("password_fields", 0) < 1:
        # Some sign-in flows show the identifier screen first and only then the
        # password screen. Advance that one step, and still require the password
        # form to appear before anything is typed as a credential, so the
        # transition proof below keeps starting from an unauthenticated form.
        if before.get("identifier_fields", 0) < 1:
            return FirstPartyLoginResult.ABORTED
        if not await current():
            return FirstPartyLoginResult.ABORTED
        located = await _script(session, _LOCATE, target=target)
        if not located or not located.get("id"):
            return FirstPartyLoginResult.ABORTED
        if not await _type(session, identifier, field='id', target=target, origin=origin) or not await current():
            return FirstPartyLoginResult.ABORTED
        advanced = await _script(session, _SUBMIT_IDENTIFIER, target=target)
        if not advanced or not advanced.get("ok"):
            return FirstPartyLoginResult.ABORTED
        identifier_submitted = True
        if not await _await_password(session, current, target=target):
            return FirstPartyLoginResult.ABORTED
        before = await _script(session, _PROBE, target=target)
        if before is None or before.get("password_fields", 0) < 1:
            return FirstPartyLoginResult.ABORTED
    if not await current():
        return FirstPartyLoginResult.ABORTED
    located = await _script(session, _LOCATE, target=target)
    if not located or not located.get("pw"):
        return FirstPartyLoginResult.ABORTED
    if not identifier_submitted and located.get("id"):
        if not await _type(session, identifier, field='id', target=target, origin=origin) or not await current():
            return FirstPartyLoginResult.ABORTED
    if not (await _script(session, _FOCUS_PASSWORD, target=target) or {}).get("ok") or not await current():
        return FirstPartyLoginResult.ABORTED
    if not await _type(session, password, field='pw', target=target, origin=origin) or not await current():
        return FirstPartyLoginResult.ABORTED
    submitted = await _script(session, _SUBMIT, target=target)
    if not submitted or not submitted.get("ok"):
        # The credentials are already typed; only the activation failed. Reporting this
        # as a plain abort hid a filled form behind "nothing happened" (2026-12-03).
        return FirstPartyLoginResult.SUBMIT_UNAVAILABLE
    if return_after_submit:
        # Vault fill hands the exact target to a read-only observer. Do not keep
        # credentials alive across redirects, MFA, or a slow site response.
        return FirstPartyLoginResult.BROWSER_SUBMITTED
    for _ in range(_SETTLE_POLLS):
        await asyncio.sleep(_SETTLE_SECONDS)
        if not await current():
            return FirstPartyLoginResult.ABORTED
        after = await _script(session, _PROBE, target=target)
        if after is None:
            continue
        if after.get("password_fields", 1) == 0:
            # A departed form can be MFA, an error, or a success; this is not proof.
            return FirstPartyLoginResult.BROWSER_SUBMITTED
    # The form is still present, so the submitted credentials were not accepted.
    return FirstPartyLoginResult.RETRY


async def _keep(scope: LoginScope, identifier: str, password: str) -> bool:
    """Store the Owner's sign-in durably. Failure here must never fake a login verdict."""
    try:
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.services.identity.login_credential_vault import save

        async with AsyncSessionLocal() as db:
            saved_id = await save(db, user_id=scope.slot.user_id, origin=scope.origin,
                       identifier=identifier, password=password)
        return saved_id is not None
    except Exception:
        return False


class ConversationBrowserLoginRecipient:
    """Process-local, one-shot recipient. Only this object holds the private key."""

    def __init__(self) -> None:
        self._attempts: dict[str, _Attempt] = {}

    async def prepare(self, scope: LoginScope, *, current) -> bool:
        if (type(scope) is not LoginScope or scope.recipient_kind is not LoginRecipientKind.FIRST_PARTY
                or not scope.detached):
            return False
        if not await current():
            return False
        # Key issuance is independent of any open browser. The card exists so the Owner
        # can enter a sign-in; the browser only becomes necessary when that sign-in is
        # typed. Requiring a session here made the card unreachable until a browser
        # already showed the origin, a dependency this path does not have.
        key = str(scope.challenge_id)
        if key in self._attempts or (scope.vault_only and len(self._attempts) >= 64):
            return False
        attempt = _Attempt(scope, rsa.generate_private_key(public_exponent=65537, key_size=2048))
        self._attempts[key] = attempt
        if scope.vault_only:
            attempt.expiry = asyncio.get_running_loop().call_later(LOGIN_TTL_SECONDS, self._attempts.pop, key, None)
        return await current()

    async def public_key(self, scope: LoginScope, *, current) -> str | None:
        attempt = self._attempts.get(str(scope.challenge_id))
        if attempt is None or attempt.scope != scope or not await current() or self._attempts.get(str(scope.challenge_id)) is not attempt:
            return None
        return b64encode(attempt.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
        )).decode("ascii")

    def holds(self, scope: LoginScope) -> bool:
        """Legacy projection's process-local key availability."""
        attempt = self._attempts.get(str(scope.challenge_id))
        return attempt is not None and attempt.scope == scope

    def _take(self, scope: LoginScope) -> _Attempt | None:
        key = str(scope.challenge_id)
        attempt = self._attempts.get(key)
        if attempt is None or attempt.scope != scope:
            return None
        del self._attempts[key]
        if attempt.expiry is not None:
            attempt.expiry.cancel()
        return attempt

    async def submit(self, scope: LoginScope, envelope: LoginEnvelope, *, current) -> FirstPartyLoginResult:
        attempt = self._take(scope)
        if attempt is None:
            return FirstPartyLoginResult.ABORTED
        identifier = password = None
        try:
            if not await current():
                return FirstPartyLoginResult.ABORTED
            opened = _open(attempt, envelope)
            del attempt  # The one-shot private key is not needed during storage or browser I/O.
            if opened is None:
                return FirstPartyLoginResult.ABORTED
            identifier, password = opened
            del opened
            if scope.vault_only:
                from kait_os_main.services.execution.owner_login_offer import atomic_save_card_input

                saved = await atomic_save_card_input(scope, identifier, password)
                return FirstPartyLoginResult.VAULT_SAVED if saved else FirstPartyLoginResult.ABORTED
            await _keep(scope, identifier, password)
            # The browser is resolved here, at the moment of typing, not at key issuance.
            # Exactly one eligible session must show this origin; the recipient refuses to
            # pick between several rather than guess which one the Owner meant.
            session = await _pinned_session(scope)
            if session is None or not _eligible(session, scope) or not await current():
                return FirstPartyLoginResult.ABORTED
            # Bound the whole drive so a stalled page cannot outlive the transport
            # request that is waiting on this verdict.
            async with asyncio.timeout(RECIPIENT_DRIVE_BUDGET_SECONDS):
                return await _drive(session, identifier, password, current)
        finally:
            identifier = password = None

    async def abort(self, scope: LoginScope) -> None:
        self._take(scope)


session_login_recipient = ConversationBrowserLoginRecipient()


def install_conversation_login_recipient() -> None:
    """Bind this process's recipient as the first-party enrollment for any https origin.

    Called at backend and worker startup. Idempotent, and it never installs itself
    implicitly: a process that does not call this keeps reporting no recipient.
    """
    from .first_party_login import FirstPartyLoginEnrollment, install_first_party_login_recipient

    install_first_party_login_recipient(FirstPartyLoginEnrollment(RECIPIENT_ID, session_login_recipient))
