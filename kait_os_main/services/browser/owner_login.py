"""Owner login routing. Engine has no login private key or plaintext recipient."""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
from base64 import b64decode, b64encode
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
from fastapi import Request

from .first_party_login import PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS, enrollment_for_origin
from .login_challenge import LoginRecipientKind, LoginScope, SaveCardSlot, get_login_challenges
from .owner_auth import AuthVerdict, LoginInputVerdict

MAX_LOGIN_BODY = 16384
_OPEN = ("preparing", "arming", "pending", "claimed", "dispatching")


@dataclass(frozen=True, slots=True)
class BrowserLoginHandle:
    _outcome: Callable[[], Awaitable[AuthVerdict]] = field(repr=False)
    _abort: Callable[[], Awaitable[None]] = field(repr=False)
    detached_scope: LoginScope | None = field(default=None, repr=False)

    async def wait_status(self):
        return await self._outcome()

    async def abort(self):
        await self._abort()


async def read_bounded_json(request: Request, limit: int) -> bytearray | None:
    # Do not declare a FastAPI body or UUID path model: shared validation errors
    # can read the body and reflect validation inputs into the error response.
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return None
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        return None
    body = bytearray()
    try:
        async with asyncio.timeout(3.0):
            async for part in request.stream():
                if len(part) + len(body) > limit:
                    return None
                body.extend(part)
        return bytearray(body)
    except Exception:
        return None
    finally:
        body.clear()


def _envelope(raw: bytearray | None) -> dict | None:
    def pairs(items):
        names = {k for k, _ in items}
        if len(items) != 3 or names != {"wrapped_key", "iv", "ciphertext"}:
            raise ValueError
        return dict(items)

    try:
        if raw is None or len(raw) > MAX_LOGIN_BODY:
            return None
        body = json.loads(raw, object_pairs_hook=pairs)
        for name, low, high in (("wrapped_key", 256, 256), ("iv", 12, 12), ("ciphertext", 17, 8192)):
            value = body[name]
            if type(value) is not str or len(value) > ((high + 2) // 3) * 4:
                return None
            decoded = b64decode(value, validate=True)
            if not low <= len(decoded) <= high or b64encode(decoded).decode("ascii") != value:
                return None
        return body
    except Exception:
        return None


class DesktopLoginChannel:
    """Private Desktop bootstrap capability (not environment or user input)."""

    def __init__(self, *, port: int, capability: str):
        if type(port) is not int or not 0 < port < 65536 or type(capability) is not str or len(capability) != 64:
            raise ValueError("Invalid Desktop login channel")
        if capability != bytes.fromhex(capability).hex():
            raise ValueError("Invalid Desktop login capability")
        self._base = f"http://127.0.0.1:{port}/owner-login/v1"
        self._secret = bytes.fromhex(capability)

    async def call(self, op, scope, envelope=None):
        nonce = secrets.token_hex(16)
        body = json.dumps({"op": op, "scope": scope, **({"envelope": envelope} if envelope is not None else {})},
                          separators=(",", ":")).encode()
        def mac(direction, data):
            return hmac.digest(self._secret, f"{direction}:{nonce}:".encode() + data, "sha256").hex()
        try:
            async with asyncio.timeout(6), httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", self._base, content=body, headers={
                    "Content-Type": "application/json", "X-Kait-Nonce": nonce, "X-Kait-Mac": mac("request", body),
                }) as result:
                    if result.status_code != 200 or result.headers.get("content-encoding", "identity") != "identity":
                        return {}
                    data = bytearray()
                    async for chunk in result.aiter_raw():
                        if len(data) + len(chunk) > 1024:
                            return {}
                        data.extend(chunk)
                    signature = result.headers.get("x-kait-mac", "")
                    if not hmac.compare_digest(signature, mac("response", data)):
                        return {}
                    value = json.loads(data)
                    return value if type(value) is dict else {}
        except Exception:
            return {}



class BrowserOwnerLoginInbox:
    """Stateless coordinator; every operation reads the shared admission fence."""

    def __init__(self, store, recipient, current):
        self._store = store
        self._recipient = recipient
        self._current = current

    async def _live(self, scope: LoginScope) -> bool:
        async with asyncio.timeout(2):
            return await self._current(scope.slot) is True

    async def _input_current(self, scope: LoginScope) -> bool:
        if not scope.detached:
            return await self._live(scope)
        from kait_os_main.services.execution.owner_login_offer import protected_offer_input_is_current

        return await protected_offer_input_is_current(scope)

    async def _owned(self, challenge_id: UUID, owner_user_id: str, state: str) -> LoginScope | None:
        record = await self._store.read(challenge_id)
        if record and record[1] == state and str(record[0].slot.user_id) == owner_user_id:
            return record[0]
        return None

    async def _revoke(self, scope: LoginScope) -> None:
        try:
            async with asyncio.timeout(2):
                changed = await self._store.transition(scope, "aborted", *_OPEN)
                if not changed and await self._store.read(scope.challenge_id) is not None:
                    return
        except Exception:
            # Revocation is still useful when shared storage became unavailable;
            # the protected recipient must independently fence and expire.
            pass
        try:
            async with asyncio.timeout(2):
                await self._recipient.call("abort", scope)
        except Exception:
            pass

    async def register(self, *, challenge_id, request_id, origin, slot, detached=False, vault_only=False) -> BrowserLoginHandle | None:
        scope = None
        attempted = admitted = False
        try:
            async with asyncio.timeout(10):
                enrollment = enrollment_for_origin(origin) if detached else None
                if (vault_only and enrollment is None) or (enrollment is not None and enrollment.adapter is None):
                    return None
                kind = LoginRecipientKind.FIRST_PARTY if enrollment is not None else LoginRecipientKind.DESKTOP
                audience = self._recipient.identity()
                scope = LoginScope(challenge_id, request_id, origin,
                                   enrollment.recipient_id if enrollment is not None else audience,
                                   slot, detached=detached, recipient_kind=kind,
                                   recipient_audience=audience if enrollment is not None else None, vault_only=vault_only)
                if LoginScope.decode(scope.encode()) != scope or not await self._live(scope):
                    return None
                if vault_only:
                    # This scope is issuance metadata only; no attempt or private key yet.
                    async def unused():
                        return "aborted"

                    async def nop():
                        return None

                    return BrowserLoginHandle(unused, nop, scope)
                attempted = True
                if not await self._store.begin(scope):
                    attempted = False
                    return None
                response = await self._recipient.call("prepare", scope)
                if response != {"prepared": True} or not await self._live(scope):
                    return None
                admitted = await self._store.transition(scope, "pending", "arming")
                if admitted:
                    return BrowserLoginHandle(lambda: self._wait(scope), lambda: self._revoke(scope),
                                              scope if detached else None)
        except Exception:
            return None
        finally:
            if attempted and not admitted:
                await self._revoke(scope)
        return None

    async def _wait(self, scope: LoginScope) -> AuthVerdict:
        while True:
            try:
                async with asyncio.timeout(3):
                    record = await self._store.read(scope.challenge_id)
                    if record is None or record[0] != scope or record[1] == "aborted":
                        return "aborted"
                    if not await self._live(scope):
                        return "aborted"
                    if record[1] == "verified":
                        return "verified"
            except Exception:
                return "aborted"
            await asyncio.sleep(0.75)

    async def prepare_save_attempt(self, *, user_id, session_id, execution_id, request_id, card_id, origin):
        from kait_os_main.services.execution.owner_login_offer import _load, _matches_protected_scope, _uow

        scope = None
        started = ready = False
        try:
            async with asyncio.timeout(10):
                enrollment = enrollment_for_origin(origin)
                if enrollment is None or enrollment.adapter is None:
                    return None
                async with _uow().open("browser_login.save_attempt") as db:
                    offer = await _load(db, execution_id, request_id=request_id)
                    if offer is None or (offer.user_id, offer.session_id) != (user_id, session_id):
                        return None
                    scope = LoginScope(uuid4(), request_id, origin, enrollment.recipient_id,
                                       SaveCardSlot(user_id, session_id, offer.ai_instance_id, execution_id),
                                       detached=True, recipient_kind=LoginRecipientKind.FIRST_PARTY,
                                       recipient_audience=self._recipient.identity(), vault_only=True, card_id=card_id)
                    if not _matches_protected_scope(offer, scope):
                        return None
                if not await self._input_current(scope):
                    return None
                started = await self._store.begin(scope)
                if not started or await self._recipient.call("prepare", scope) != {"prepared": True}:
                    return None
                if not await self._store.transition(scope, "pending", "arming"):
                    return None
                key = await self.public_key(scope.challenge_id, str(user_id), save_attempt=True)
                if key is not None:
                    ready = True
                    return {"attempt_id": str(scope.challenge_id), "public_key_spki": key}
        except Exception:
            return None
        finally:
            if started and not ready:
                await self._revoke(scope)
        return None

    async def public_key(self, challenge_id: UUID, owner_user_id: str, *, save_attempt: bool = False) -> str | None:
        try:
            async with asyncio.timeout(10):
                scope = await self._owned(challenge_id, owner_user_id, "pending")
                if scope is None or (scope.card_id is not None) != save_attempt:
                    return None
                if not await self._input_current(scope):
                    if not scope.detached:
                        await self._revoke(scope)
                    return None
                key = (await self._recipient.call("key", scope)).get("public_key_spki")
                if (type(key) is str and 0 < len(key) <= 512 and await self._input_current(scope)
                        and await self._owned(challenge_id, owner_user_id, "pending") == scope):
                    return key
        except Exception:
            return None
        return None

    async def submit(self, challenge_id: UUID, owner_user_id: str, raw: bytearray | None) -> LoginInputVerdict:
        scope = None
        owns_claim = False
        verified = False
        try:
            async with asyncio.timeout(PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS + 2):
                scope = await self._owned(challenge_id, owner_user_id, "pending")
                if scope is None:
                    return "aborted"
                if not await self._input_current(scope):
                    if not scope.detached:
                        await self._revoke(scope)
                    return "aborted"
                envelope = _envelope(raw)
                # A malformed submission consumes the one-shot attempt, never the durable card.
                owns_claim = await self._store.transition(scope, "claimed", "pending")
                if not owns_claim or envelope is None:
                    return "aborted"
                status = (await self._recipient.call("submit", scope, envelope)).get("status")
                if scope.vault_only:
                    # Only the recipient with the atomic vault/evidence commit can say saved.
                    verified = status == "saved"
                    if verified:
                        try:
                            await self._store.transition(scope, "saved", "dispatching")
                        except Exception:
                            pass  # No ephemeral receipt is necessary after the durable commit.
                    return "saved" if verified else "aborted"
                if not await self._input_current(scope):
                    return "aborted"
                if status not in ("verified", "retry"):
                    return "aborted"
                if status == "verified":
                    verified = await self._store.transition(scope, "verified", "dispatching")
                    if verified and scope.detached:
                        from kait_os_main.services.execution.owner_login_offer import record_protected_recipient_verification

                        verified_evidence = await record_protected_recipient_verification(scope)
                        return "verified" if verified_evidence else "aborted"
                    return "verified" if verified else "aborted"
                # Return retry only if this response, not a concurrent cancellation, closes the claim.
                if await self._store.transition(scope, "aborted", "dispatching"):
                    await self._recipient.call("abort", scope)
                    return "retry"
        except Exception:
            return "aborted"
        finally:
            if owns_claim and not verified:
                await self._revoke(scope)
        return "aborted"


def get_browser_owner_login() -> BrowserOwnerLoginInbox:
    # Never install a registry or Future into one process. Each call constructs an
    # adapter to Redis, exact browser-owner transport, and the execution SSOT.
    from kait_os_main.services.execution.browser_login_input import login_scope_is_current

    from .login_control import BrowserLoginControlPlane

    return BrowserOwnerLoginInbox(get_login_challenges(), BrowserLoginControlPlane(), login_scope_is_current)


async def revoke_detached_browser_login(offer) -> None:
    """Release the exact recipient pin after the durable offer was cancelled."""
    from kait_os_main.services.execution.owner_login_offer import _matches_protected_scope

    try:
        async with asyncio.timeout(4):
            inbox = get_browser_owner_login()
            challenge = await inbox._store.read(offer.challenge_id)
            if challenge is not None and challenge[0].detached and _matches_protected_scope(offer, challenge[0]):
                await inbox._revoke(challenge[0])
    except Exception:
        # The durable close already denies key/submit; the recipient also expires independently.
        pass


async def register_browser_login(**scope) -> BrowserLoginHandle | None:
    return await get_browser_owner_login().register(**scope)
