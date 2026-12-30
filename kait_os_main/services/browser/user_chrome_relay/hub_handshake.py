"""Connector hub handshakes: the plain frames exchanged before a control channel exists.

* Pairing (the owner's one approval): one-time tickets (``PairingTickets``) and the ECDH P-256 +
  HKDF key exchange, confirmed in both directions before the trust becomes active.
* Reconnect: mutual proof of the stored trust key, the hub first; failed extension proofs are
  rate limited per trust (``AuthRateLimiter``).

Both end in ``EstablishedChannel`` (the trust record, the channel keys, what the extension said
about itself); ``hub.ConnectorHub`` turns it into a ``hub_control.ControlConnection``. Nothing here
logs keys, tickets, nonces or proofs; trust ids are logged by their first six characters.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import string
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from . import hub_protocol as control
from .connector_crypto import (
    KEY_GENERATION,
    ChannelKeys,
    ConnectorCryptoError,
    auth_extension_message,
    auth_server_message,
    derive_channel_keys,
    derive_trust_key,
    ecdh_shared_secret,
    generate_ecdh_keypair,
    mac_b64u,
    new_identifier,
    new_nonce,
    new_ticket,
    pair_extension_message,
    pair_server_message,
    verify_mac,
)
from .errors import PairingFailedError
from .trust_store import TRUST_STATUS_PENDING, TrustRecord, TrustStore, TrustStoreUnavailableError, utc_now

logger = logging.getLogger("kait.user_chrome_relay.hub")

PAIRING_CODE_ALPHABET = "".join(ch for ch in string.ascii_uppercase + string.digits if ch not in "0O1IL")

PAIRING_STATE_WAITING = "waiting"
PAIRING_STATE_CLAIMED = "claimed"
PAIRING_STATE_APPROVED = "approved"
PAIRING_STATE_DENIED = "denied"
PAIRING_STATE_EXPIRED = "expired"
PAIRING_STATE_FAILED = "failed"
PAIRING_STATE_CANCELLED = "cancelled"

PAIRING_ERROR_EXPIRED = "pairing_expired"
PAIRING_ERROR_BURNED = "pairing_burned"
PAIRING_ERROR_EXTENSION_NOT_PINNED = "extension_not_pinned"
PAIRING_ERROR_INTERRUPTED = "pairing_interrupted"
PAIRING_ERROR_KEY_CONFIRMATION = "key_confirmation_failed"
PAIRING_ERROR_STORE = "trust_store_unavailable"
PAIRING_ERROR_CANCELLED = "pairing_cancelled"

_OPEN_STATES = (PAIRING_STATE_WAITING, PAIRING_STATE_CLAIMED)
#: Finished pairing requests are kept this long so their outcome can still be read.
_FINISHED_RETENTION_S = 3600.0


@dataclass(frozen=True, slots=True)
class PairingStart:
    """Display-safe facts of one pairing request (the code the owner compares, when it expires)."""

    pairing_id: str
    code: str
    family: str
    expires_at: datetime
    expires_in_s: int


@dataclass(frozen=True, slots=True)
class PairingOutcome:
    pairing_id: str
    state: str
    trust_id: str | None = None
    error_code: str | None = None
    family: str = ""


@dataclass(slots=True)
class PairingTicket:
    pairing_id: str
    ticket: str = field(repr=False)
    code: str
    user_id: str
    family: str
    profile_directory: str | None
    allowed_extension_ids: frozenset[str]
    account_hint: str
    created_at: float
    expires_at: float
    expires_at_wall: datetime
    state: str = PAIRING_STATE_WAITING
    trust_id: str | None = None
    error_code: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def outcome(self) -> PairingOutcome:
        return PairingOutcome(self.pairing_id, self.state, self.trust_id, self.error_code, self.family)


def new_pairing_code() -> str:
    return "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(6))


class PairingTickets:
    """The hub's open pairing requests: issue, match in constant time, finish once, expire, burn."""

    def __init__(self, *, ttl_s: float, grace_s: float, max_failures: int, clock: Callable[[], float]) -> None:
        self.ttl_s = ttl_s
        self.grace_s = grace_s
        self.max_failures = max_failures
        self._clock = clock
        self.tickets: dict[str, PairingTicket] = {}
        self._failures = 0

    def issue(
        self,
        *,
        user_id: str,
        family: str,
        allowed_extension_ids: frozenset[str],
        profile_directory: str | None,
        account_hint: str,
    ) -> PairingStart:
        self.expire()
        now = self._clock()
        ticket = PairingTicket(
            pairing_id=new_identifier(),
            ticket=new_ticket(),
            code=new_pairing_code(),
            user_id=str(user_id),
            family=family,
            profile_directory=profile_directory,
            allowed_extension_ids=allowed_extension_ids,
            account_hint=account_hint[:16],
            created_at=now,
            expires_at=now + self.ttl_s + self.grace_s,
            expires_at_wall=utc_now() + timedelta(seconds=self.ttl_s),
        )
        self.tickets[ticket.pairing_id] = ticket
        return PairingStart(
            pairing_id=ticket.pairing_id,
            code=ticket.code,
            family=family,
            expires_at=ticket.expires_at_wall,
            expires_in_s=int(self.ttl_s),
        )

    def waiting(self, pairing_id: str) -> PairingTicket:
        """The request if it still waits for the owner, else ``PairingFailedError(pairing_expired)``."""
        ticket = self.tickets.get(pairing_id)
        if ticket is None or ticket.state != PAIRING_STATE_WAITING:
            raise PairingFailedError(PAIRING_ERROR_EXPIRED, "the pairing request is no longer open")
        return ticket

    def outcome(self, pairing_id: str) -> PairingOutcome | None:
        self.expire()
        ticket = self.tickets.get(pairing_id)
        return ticket.outcome() if ticket is not None else None

    async def wait(self, pairing_id: str, timeout: float) -> PairingOutcome:
        ticket = self.tickets.get(pairing_id)
        if ticket is None:
            raise PairingFailedError(PAIRING_ERROR_EXPIRED, "the pairing request is no longer open")
        remaining = max(0.0, ticket.expires_at - self._clock())
        # The approval window bounds only the owner's click; a claimed request (Allow was pressed)
        # is settled by its handshake deadline, however late in the window it was claimed.
        limit = timeout if ticket.state == PAIRING_STATE_CLAIMED else min(timeout, remaining)
        try:
            await asyncio.wait_for(ticket.done.wait(), timeout=limit)
        except TimeoutError:
            if ticket.state == PAIRING_STATE_WAITING and self._clock() >= ticket.expires_at:
                self.finish(ticket, PAIRING_STATE_EXPIRED, PAIRING_ERROR_EXPIRED)
        return ticket.outcome()

    def cancel(self, pairing_id: str) -> None:
        ticket = self.tickets.get(pairing_id)
        if ticket is not None and ticket.state == PAIRING_STATE_WAITING:
            self.finish(ticket, PAIRING_STATE_CANCELLED, PAIRING_ERROR_CANCELLED)

    def cancel_all(self) -> None:
        for ticket in list(self.tickets.values()):
            self.finish(ticket, PAIRING_STATE_CANCELLED, PAIRING_ERROR_CANCELLED)

    def finish(self, ticket: PairingTicket, state: str, error_code: str | None = None, trust_id: str | None = None) -> None:
        """Settle a request once; the ticket secret is dropped with it."""
        if ticket.state not in _OPEN_STATES:
            return
        ticket.state = state
        ticket.error_code = error_code
        ticket.trust_id = trust_id
        ticket.ticket = ""
        ticket.done.set()

    def expire(self) -> None:
        now = self._clock()
        for pairing_id, ticket in list(self.tickets.items()):
            if ticket.state == PAIRING_STATE_WAITING and now >= ticket.expires_at:
                self.finish(ticket, PAIRING_STATE_EXPIRED, PAIRING_ERROR_EXPIRED)
            if ticket.state not in _OPEN_STATES and now - ticket.created_at > _FINISHED_RETENTION_S:
                del self.tickets[pairing_id]

    def match(self, provided: str) -> PairingTicket | None:
        """Constant-time comparison against every open ticket (the frame names no pairing id)."""
        found: PairingTicket | None = None
        for ticket in self.tickets.values():
            if ticket.state != PAIRING_STATE_WAITING or not ticket.ticket:
                continue
            if hmac.compare_digest(ticket.ticket.encode("ascii"), provided.encode("ascii", "replace")):
                found = ticket
        return found

    def record_failure(self) -> None:
        """A wrong ticket: after ``max_failures`` every open request is burned (guessing stops paying)."""
        self._failures += 1
        if self._failures >= self.max_failures:
            logger.warning("[ConnectorHub] too many wrong pairing tickets; open pairing requests were burned")
            for ticket in list(self.tickets.values()):
                self.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_BURNED)
            self._failures = 0


class AuthRateLimiter:
    """Failed extension proofs per trust inside a sliding window (close 4429 once over the limit)."""

    def __init__(self, *, window_s: float, limit: int, clock: Callable[[], float]) -> None:
        self.window_s = window_s
        self.limit = limit
        self._clock = clock
        self.failures: dict[str, deque[float]] = {}

    def limited(self, trust_id: str) -> bool:
        failures = self.failures.get(trust_id)
        if not failures:
            return False
        horizon = self._clock() - self.window_s
        while failures and failures[0] < horizon:
            failures.popleft()
        return len(failures) >= self.limit

    def record(self, trust_id: str) -> None:
        self.failures.setdefault(trust_id, deque(maxlen=64)).append(self._clock())


@dataclass(frozen=True, slots=True)
class EstablishedChannel:
    """A finished handshake: who the browser is and the keys of this one connection."""

    record: TrustRecord
    keys: ChannelKeys
    description: control.ExtensionDescription
    paused: bool = False
    host_version: str | None = None
    #: The pairing request this channel answered (None for a reconnect). The hub settles it as
    #: approved only after the welcome frame went out.
    ticket: PairingTicket | None = None


async def send_plain(ws: ServerConnection, payload: dict[str, object]) -> None:
    await ws.send(json.dumps(payload, separators=(",", ":")))


async def abandon_pending(store: TrustStore, trust_id: str) -> None:
    """A pairing that did not finish leaves no trust behind, pending or just activated (the row carries a key)."""
    with contextlib.suppress(TrustStoreUnavailableError):
        await store.delete(trust_id)


async def pair_handshake(
    ws: ServerConnection,
    message: dict[str, object],
    extension_id: str,
    *,
    tickets: PairingTickets,
    store: TrustStore,
    install_id: str,
    client_name: str,
    clock: Callable[[], float],
) -> EstablishedChannel | None:
    """The owner approved (or declined) in the extension: key exchange + confirmation both ways.

    Returns None after closing the socket when the pairing does not complete; the ticket is then
    settled with the reason, on every way out. On success the trust is active in the store and the
    ticket is still claimed: the hub settles it once the extension confirmed the welcome.
    """
    request = control.parse_pair(message)
    ticket = tickets.match(request.ticket)
    if ticket is None:
        tickets.record_failure()
        await ws.close(control.CLOSE_GONE, "pairing request expired or already used")
        return None
    if clock() >= ticket.expires_at:
        tickets.finish(ticket, PAIRING_STATE_EXPIRED, PAIRING_ERROR_EXPIRED)
        await ws.close(control.CLOSE_GONE, "pairing request expired")
        return None
    if extension_id not in ticket.allowed_extension_ids:
        tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_EXTENSION_NOT_PINNED)
        await ws.close(control.CLOSE_FORBIDDEN, "this extension is not the one KAIT expects")
        return None
    ticket.state = PAIRING_STATE_CLAIMED
    channel: EstablishedChannel | None = None
    try:
        channel = await _complete_claimed_pairing(
            ws, request, ticket, extension_id, tickets=tickets, store=store, install_id=install_id, client_name=client_name
        )
    finally:
        if channel is None:
            # Every way out that is not success settles the request: the handshake deadline, a
            # cancellation, a surprise error. Settling twice is a no-op, so a reason set below wins.
            tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_INTERRUPTED)
    return channel


async def _complete_claimed_pairing(
    ws: ServerConnection,
    request: control.PairRequest,
    ticket: PairingTicket,
    extension_id: str,
    *,
    tickets: PairingTickets,
    store: TrustStore,
    install_id: str,
    client_name: str,
) -> EstablishedChannel | None:
    """The pairing after its ticket was claimed; ``pair_handshake`` settles the request on failure."""
    if not request.approved:
        tickets.finish(ticket, PAIRING_STATE_DENIED)
        with contextlib.suppress(ConnectionClosed):
            await send_plain(ws, {"type": "pair_declined"})
        await ws.close(control.CLOSE_NORMAL, "declined")
        return None
    trust_id = new_identifier()
    server_nonce = new_nonce()
    assert request.ecdh_public is not None and request.client_nonce is not None
    try:
        keypair = generate_ecdh_keypair()
        shared = ecdh_shared_secret(keypair, request.ecdh_public)
        trust_key = derive_trust_key(
            shared,
            ticket=ticket.ticket,
            trust_id=trust_id,
            install_id=install_id,
            extension_id=extension_id,
            pairing_code=ticket.code,
        )
    except ConnectorCryptoError:
        tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_INTERRUPTED)
        await ws.close(control.CLOSE_PROTOCOL, "invalid key exchange")
        return None
    now = utc_now()
    description = request.description
    record = TrustRecord(
        trust_id=trust_id,
        user_id=ticket.user_id,
        install_id=install_id,
        extension_id=extension_id,
        browser_family=ticket.family,
        profile_directory=ticket.profile_directory,
        status=TRUST_STATUS_PENDING,
        key=trust_key,
        created_at=now,
        key_created_at=now,
        extension_version=description.version[:64],
        browser_product=description.browser_product[:128],
        account_hint=ticket.account_hint,
    )
    try:
        await store.add_pending(record)
    except TrustStoreUnavailableError:
        logger.warning("[ConnectorHub] trust store unavailable during pairing", exc_info=True)
        tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_STORE)
        await ws.close(1011, "KAIT could not store the pairing")
        return None
    activated: TrustRecord | None = None
    try:
        await send_plain(
            ws,
            {
                "type": "paired",
                "protocol": control.CONTROL_PROTOCOL_VERSION,
                "trust_id": trust_id,
                "install_id": install_id,
                "client_name": client_name,
                "account_hint": ticket.account_hint,
                "ecdh_public": keypair.public_b64u,
                "server_nonce": server_nonce,
                "key_confirm": mac_b64u(trust_key, pair_server_message(trust_id, install_id, request.client_nonce, server_nonce)),
            },
        )
        key_confirm = control.parse_paired_ack(control.decode_plain_frame(await ws.recv()))
        expected = pair_extension_message(trust_id, install_id, server_nonce, request.client_nonce)
        if not verify_mac(trust_key, expected, key_confirm):
            await abandon_pending(store, trust_id)
            tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_KEY_CONFIRMATION)
            await ws.close(control.CLOSE_AUTH, "key confirmation failed")
            return None
        activated = await store.activate(trust_id, at=utc_now())
        if activated is None:
            await abandon_pending(store, trust_id)
            tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_STORE)
            await ws.close(1011, "KAIT could not store the pairing")
            return None
    except (ConnectionClosed, control.ControlProtocolError, TrustStoreUnavailableError) as exc:
        await abandon_pending(store, trust_id)
        tickets.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_INTERRUPTED)
        if not isinstance(exc, ConnectionClosed):
            await ws.close(control.CLOSE_PROTOCOL, "pairing did not complete")
        return None
    finally:
        if activated is None:
            await abandon_pending(store, trust_id)
    keys = derive_channel_keys(
        trust_key,
        trust_id=trust_id,
        generation=KEY_GENERATION,
        client_nonce=request.client_nonce,
        server_nonce=server_nonce,
    )
    return EstablishedChannel(record=activated, keys=keys, description=description, ticket=ticket)


async def auth_handshake(
    ws: ServerConnection,
    message: dict[str, object],
    extension_id: str,
    *,
    store: TrustStore,
    install_id: str,
    limiter: AuthRateLimiter,
) -> EstablishedChannel | None:
    """A paired browser reconnects: the hub proves the trust key first, then the extension does.

    Returns None after closing the socket when authentication fails. A revoked trust (tombstone)
    still authenticates, so the hub can deliver the revocation over the authenticated channel.
    """
    hello = control.parse_hello(message)
    record: TrustRecord | None = None
    if hello.install_id == install_id:
        try:
            record = await store.get(hello.trust_id)
        except TrustStoreUnavailableError:
            logger.warning("[ConnectorHub] trust store unavailable during reconnect", exc_info=True)
            await ws.close(1011, "KAIT could not read its pairings")
            return None
    if record is None or record.status == TRUST_STATUS_PENDING or record.install_id != install_id:
        # Not authenticated: the extension only marks the trust stale and keeps its key.
        with contextlib.suppress(ConnectionClosed):
            await send_plain(ws, {"type": "auth_failed", "code": control.AUTH_FAILED_UNKNOWN_TRUST})
        await ws.close(control.CLOSE_AUTH, "unknown trust")
        return None
    if extension_id != record.extension_id:
        await ws.close(control.CLOSE_FORBIDDEN, "extension id does not match the pairing")
        return None
    if limiter.limited(record.trust_id):
        await ws.close(control.CLOSE_RATE_LIMITED, "too many failed attempts")
        return None
    server_nonce = new_nonce()
    await send_plain(
        ws,
        {
            "type": "challenge",
            "generation": KEY_GENERATION,
            "server_nonce": server_nonce,
            "server_proof": mac_b64u(
                record.key,
                auth_server_message(record.trust_id, record.install_id, KEY_GENERATION, hello.client_nonce, server_nonce),
            ),
        },
    )
    try:
        raw = await ws.recv()
    except ConnectionClosed:
        # The extension rejected our proof (or went away) without answering: not its failure.
        return None
    proof = control.parse_auth(control.decode_plain_frame(raw))
    expected = auth_extension_message(record.trust_id, record.install_id, KEY_GENERATION, server_nonce, hello.client_nonce)
    if not verify_mac(record.key, expected, proof):
        limiter.record(record.trust_id)
        logger.warning("[ConnectorHub] client proof failed for trust %s", record.trust_id[:6])
        await ws.close(control.CLOSE_AUTH, "authentication failed")
        return None
    keys = derive_channel_keys(
        record.key,
        trust_id=record.trust_id,
        generation=KEY_GENERATION,
        client_nonce=hello.client_nonce,
        server_nonce=server_nonce,
    )
    return EstablishedChannel(
        record=record,
        keys=keys,
        description=hello.description,
        paused=hello.paused,
        host_version=hello.host_version,
    )


__all__ = [
    "PAIRING_CODE_ALPHABET",
    "PAIRING_ERROR_BURNED",
    "PAIRING_ERROR_CANCELLED",
    "PAIRING_ERROR_EXPIRED",
    "PAIRING_ERROR_EXTENSION_NOT_PINNED",
    "PAIRING_ERROR_INTERRUPTED",
    "PAIRING_ERROR_KEY_CONFIRMATION",
    "PAIRING_ERROR_STORE",
    "PAIRING_STATE_APPROVED",
    "PAIRING_STATE_CANCELLED",
    "PAIRING_STATE_CLAIMED",
    "PAIRING_STATE_DENIED",
    "PAIRING_STATE_EXPIRED",
    "PAIRING_STATE_FAILED",
    "PAIRING_STATE_WAITING",
    "AuthRateLimiter",
    "EstablishedChannel",
    "PairingOutcome",
    "PairingStart",
    "PairingTicket",
    "PairingTickets",
    "abandon_pending",
    "auth_handshake",
    "new_pairing_code",
    "pair_handshake",
    "send_plain",
]
