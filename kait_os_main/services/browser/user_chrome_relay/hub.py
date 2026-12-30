"""Connector hub: KAIT's always-on end of the browser connector (approve once, reconnect on its own).

Standard shape (Claude in Chrome, the ChatGPT and Claude Code browser extensions): the owner
approves a pairing once; afterwards the extension reconnects by itself whenever KAIT runs, and
each AI task gets a data-plane session in its own tab group without another prompt. Two planes:

* control plane (this module, ``hub_protocol.py``, ``hub_handshake.py``, ``hub_control.py``): one WebSocket per trusted
  browser profile at ``ws://127.0.0.1:<ephemeral>/connector``. Pairing (ECDH + HKDF,
  ``connector_crypto``) creates the trust; reconnects are mutually authenticated (the hub proves
  itself first) and channel-bound (MAC envelope per frame); ``hub_gate.py`` decides what may open one. The hub offers sessions, ends them,
  delivers revocations and hears the owner's stop/resume. Accepted sessions are kept per trust
  (``hub_sessions.SessionLedger``), not per connection: they outlive a dropped control connection,
  and whichever connection of the trust is live carries their ``session_end``.
* data plane (``relay.py``): one relay per session, pinned to the trust's single extension id,
  unlocked by a token both sides derive from the control connection.

Discovery: the hub writes ``endpoint_file.EndpointFile`` (address + boot id, no secrets); the
native messaging helper hands it to the extension. The hub binds 127.0.0.1 only, checks ``Host``
(DNS rebinding) and ``Origin`` (the union of pinned connector ids; each pairing ticket and trust
then narrows it to exactly one id), limits unauthenticated sockets and handshake time, and
rate-limits failed proofs per trust (close 4429).

A connection counts (views, offers) only once its handshake finished inside the deadline and the
welcome went out; a pairing counts only once the extension's first authenticated frame proves the
welcome arrived. The extension keeps a new pairing's key only if the welcome reaches it, so the hub
deletes the new trust on every other way out: both sides follow the same rule.

Revocation takes effect when the trust status changes in the store: nothing is offered for a
revoked trust, and its live sessions are ended at once. Delivering the revocation to the browser
(so it deletes its key too) is follow-up work done over the authenticated channel, now or at the
next reconnect. An owner's Stop or a revocation that happens while the browser sets up an offered
session wins over its acceptance (``hub_sessions.TrustInterruptions``).

Never logged: keys, tickets, nonces, MACs, relay tokens, page URLs or titles. Trust ids are logged
by their first six characters.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from urllib.parse import quote

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from . import hub_protocol as control
from . import protocol as wire
from .connector_crypto import derive_relay_token, new_identifier
from .endpoint_file import EndpointFile
from .errors import PairingFailedError, SessionOfferError
from .hub_control import ControlClosedError, ControlConnection, SessionAnswer
from .hub_gate import LOOPBACK_HOST as _LOOPBACK_HOST
from .hub_gate import gate_request, origin_extension_id
from .hub_handshake import (
    PAIRING_ERROR_BURNED,
    PAIRING_ERROR_CANCELLED,
    PAIRING_ERROR_EXPIRED,
    PAIRING_ERROR_EXTENSION_NOT_PINNED,
    PAIRING_ERROR_INTERRUPTED,
    PAIRING_ERROR_KEY_CONFIRMATION,
    PAIRING_ERROR_STORE,
    PAIRING_STATE_APPROVED,
    PAIRING_STATE_CANCELLED,
    PAIRING_STATE_CLAIMED,
    PAIRING_STATE_DENIED,
    PAIRING_STATE_EXPIRED,
    PAIRING_STATE_FAILED,
    PAIRING_STATE_WAITING,
    AuthRateLimiter,
    EstablishedChannel,
    PairingOutcome,
    PairingStart,
    PairingTicket,
    PairingTickets,
    abandon_pending,
    auth_handshake,
    pair_handshake,
)
from .hub_sessions import OfferedSession, SessionLedger
from .hub_types import (
    OFFER_ERROR_BUSY,
    OFFER_ERROR_NOT_CONNECTED,
    OFFER_ERROR_PAUSED,
    OFFER_ERROR_POLICY_DISABLED,
    OFFER_ERROR_POLICY_UNAVAILABLE,
    OFFER_ERROR_REFUSED,
    OFFER_ERROR_RELOAD_REQUIRED,
    OFFER_ERROR_TIMEOUT,
    OFFER_ERROR_TRUST_REVOKED,
    HubConfig,
    PolicyCheck,
    RevokeResult,
    SessionLease,
    TrustConnectionView,
)
from .policy import EXTENSION_ID_PATTERN, RelayConfig, RelayMethodPolicy
from .relay import RelayHandle, start_user_chrome_relay
from .trust_store import (
    REVOKED_BY_BROWSER,
    REVOKED_BY_STUDIO,
    TOMBSTONE_RETENTION,
    TRUST_STATUS_PENDING,
    TrustStore,
    TrustStoreUnavailableError,
    utc_now,
)

logger = logging.getLogger("kait.user_chrome_relay.hub")
_transport_logger = logging.getLogger("kait.user_chrome_relay.hub.transport")
_transport_logger.setLevel(logging.WARNING)

#: A finished handshake: the connection, the pairing's first extension frame, the pairing request.
_Established = tuple[ControlConnection, dict[str, object] | None, PairingTicket | None]


async def _allow_everything(_user_id: str) -> bool:
    return True


class ConnectorHub:
    """The KAIT-side control plane for one KAIT installation (one per API process)."""

    def __init__(
        self,
        config: HubConfig,
        store: TrustStore,
        *,
        policy_allows: PolicyCheck | None = None,
        relay_starter: Callable[[RelayConfig], Awaitable[RelayHandle]] = start_user_chrome_relay,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.store = store
        self._policy_allows = policy_allows or _allow_everything
        self._start_relay = relay_starter
        self._clock = clock
        self._server: Server | None = None
        self._port: int | None = None
        self._pairings = PairingTickets(
            ttl_s=config.pairing_ttl_s,
            grace_s=config.pairing_grace_s,
            max_failures=config.max_ticket_failures,
            clock=clock,
        )
        self._controls: dict[str, ControlConnection] = {}
        self._sessions = SessionLedger()
        self._auth_limiter = AuthRateLimiter(
            window_s=config.auth_failure_window_s, limit=config.auth_failure_limit, clock=clock
        )
        self._unauthenticated = 0
        self._tasks: set[asyncio.Task[None]] = set()
        self._changed = asyncio.Condition()
        self._endpoint: EndpointFile | None = None
        self.endpoint_error: str | None = None
        self._closing = False
        self._last_policy_check = 0.0

    # ================================================================ lifecycle
    async def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("hub already started")
        self._server = await serve(
            self._handle_connection,
            _LOOPBACK_HOST,
            0,
            process_request=self._process_request,
            server_header=None,
            compression=None,
            max_size=control.MAX_CONTROL_FRAME_BYTES,
            max_queue=32,
            ping_interval=20,
            ping_timeout=20,
            open_timeout=10,
            close_timeout=5,
            logger=_transport_logger,
        )
        sockets = list(self._server.sockets)
        if len(sockets) != 1:
            self._server.close()
            await self._server.wait_closed()
            raise RuntimeError("hub must listen on exactly one loopback socket")
        self._port = int(sockets[0].getsockname()[1])
        if self.config.endpoint_directory is not None:
            try:
                self._endpoint = EndpointFile(
                    self.config.endpoint_directory,
                    install_id=self.config.install_id,
                    ws_url=self.ws_url,
                    client_name=self.config.client_name,
                )
                self._endpoint.write()
            except OSError as exc:
                self._endpoint = None
                self.endpoint_error = type(exc).__name__
                logger.warning("[ConnectorHub] endpoint file could not be written; automatic reconnect is off", exc_info=True)
        self._spawn(self._monitor(), name="connector-hub-monitor")
        with contextlib.suppress(TrustStoreUnavailableError):
            purged = await self.store.purge_tombstones(before=utc_now() - TOMBSTONE_RETENTION)
            if purged:
                logger.info("[ConnectorHub] purged %s revocation(s) never delivered to a browser", purged)
        logger.info("[ConnectorHub] listening on loopback port %s", self._port)

    async def close(self) -> None:
        """KAIT is shutting down: tell connected browsers (1001), end sessions, drop the endpoint file."""
        self._closing = True
        self._pairings.cancel_all()
        for session in self._sessions.all():
            session.ended = True
            with contextlib.suppress(Exception):
                await session.handle.close("KAIT is shutting down", code=wire.END_REASON_CLOSED_BY_KAIT)
        self._sessions.clear()
        for connection in list(self._controls.values()):
            await connection.close(control.CLOSE_GOING_AWAY, "KAIT is shutting down")
        self._controls.clear()
        if self._endpoint is not None:
            with contextlib.suppress(OSError):
                self._endpoint.remove()
        for task in list(self._tasks):
            if task is not asyncio.current_task():
                task.cancel()
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    @property
    def running(self) -> bool:
        return self._server is not None and not self._closing

    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("hub not started")
        return self._port

    @property
    def ws_url(self) -> str:
        return f"ws://{_LOOPBACK_HOST}:{self.port}{control.CONNECTOR_WS_PATH}"

    @property
    def endpoint_written(self) -> bool:
        return self._endpoint is not None

    def _spawn(self, coro: Awaitable[None], *, name: str) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(coro, name=name)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _notify_changed(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    # ================================================================ pairing
    def issue_pairing(
        self,
        *,
        user_id: str,
        family: str,
        allowed_extension_ids: frozenset[str],
        profile_directory: str | None = None,
        account_hint: str = "",
    ) -> PairingStart:
        """A one-time pairing request for one browser; the ticket stays inside the hub."""
        if not self.running:
            raise PairingFailedError("hub_unavailable", "the browser connector hub is not running")
        ids = frozenset(item for item in allowed_extension_ids if EXTENSION_ID_PATTERN.fullmatch(item))
        if not ids:
            raise ValueError("allowed_extension_ids must hold at least one extension id")
        return self._pairings.issue(
            user_id=str(user_id),
            family=family,
            profile_directory=profile_directory,
            allowed_extension_ids=ids,
            account_hint=account_hint,
        )

    def pairing_connect_url(self, pairing_id: str, extension_id: str) -> str:
        """The approval page URL. It carries the one-time ticket: never log or display it."""
        ticket = self._pairings.waiting(pairing_id)
        if extension_id not in ticket.allowed_extension_ids:
            raise ValueError("extension_id is not pinned for this pairing")
        fragment = "&".join(
            [
                f"v={control.CONTROL_PROTOCOL_VERSION}",
                "mode=pair",
                f"hub={quote(self.ws_url, safe='')}",
                f"ticket={ticket.ticket}",
                f"install={self.config.install_id}",
                f"client={quote(self.config.client_name, safe='')}",
                f"code={ticket.code}",
            ]
        )
        return f"chrome-extension://{extension_id}/ui/connect.html#{fragment}"

    def resume_connect_url(self, extension_id: str) -> str:
        """The owner-initiated reconnect page (no approval, no secret): used when the helper is missing."""
        if not EXTENSION_ID_PATTERN.fullmatch(extension_id or ""):
            raise ValueError("extension_id must be a 32 character extension id")
        fragment = "&".join(
            [
                f"v={control.CONTROL_PROTOCOL_VERSION}",
                "mode=resume",
                f"hub={quote(self.ws_url, safe='')}",
                f"install={self.config.install_id}",
                f"client={quote(self.config.client_name, safe='')}",
            ]
        )
        return f"chrome-extension://{extension_id}/ui/connect.html#{fragment}"

    def pairing_outcome(self, pairing_id: str) -> PairingOutcome | None:
        return self._pairings.outcome(pairing_id)

    def pairing_outcome_for(self, pairing_id: str, user_id: str) -> PairingOutcome | None:
        """A pairing request's outcome, only for the account that asked for it (Studio's poll)."""
        outcome = self._pairings.outcome(pairing_id)
        ticket = self._pairings.tickets.get(pairing_id)
        if outcome is None or ticket is None or ticket.user_id != str(user_id):
            return None
        return outcome

    async def wait_pairing(self, pairing_id: str, timeout: float) -> PairingOutcome:
        outcome = await self._pairings.wait(pairing_id, timeout)
        if outcome.state == PAIRING_STATE_CLAIMED:
            # The owner already pressed Allow: the handshake settles the request within its deadline.
            outcome = await self._pairings.wait(pairing_id, self.config.handshake_timeout_s + 1.0)
        return outcome

    def cancel_pairing(self, pairing_id: str) -> None:
        self._pairings.cancel(pairing_id)

    # ============================================================ HTTP gate
    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        return gate_request(
            request,
            port=self._port,
            allowed_extension_ids=self.config.allowed_extension_ids(),
            closing=self._closing,
            unauthenticated_full=self._unauthenticated >= self.config.max_unauthenticated,
        )

    # ====================================================== connection handling
    async def _handle_connection(self, ws: ServerConnection) -> None:
        origin = ws.request.headers.get("Origin") if ws.request is not None else None
        extension_id = origin_extension_id(origin, self.config.allowed_extension_ids())
        if extension_id is None:
            await ws.close(control.CLOSE_FORBIDDEN, "forbidden origin")
            return
        self._unauthenticated += 1
        counted = True
        established: _Established | None = None
        try:
            try:
                async with asyncio.timeout(self.config.handshake_timeout_s):
                    raw = await asyncio.wait_for(ws.recv(), timeout=self.config.first_frame_timeout_s)
                    message = control.decode_plain_frame(raw)
                    if message.get("type") == "pair":
                        established = await self._pair(ws, message, extension_id)
                    elif message.get("type") == "hello":
                        established = await self._authenticate(ws, message, extension_id)
                    else:
                        await ws.close(control.CLOSE_PROTOCOL, "expected pair or hello")
            except TimeoutError:
                await ws.close(control.CLOSE_TIMEOUT, "handshake timeout")
                return
            except control.UnsupportedControlProtocolError:
                await ws.close(control.CLOSE_PROTOCOL, "unsupported control protocol")
                return
            except control.ControlProtocolError as exc:
                await ws.close(control.CLOSE_PROTOCOL, f"invalid frame: {exc}"[:120])
                return
            except ConnectionClosed:
                return
            finally:
                self._unauthenticated -= 1
                counted = False
            if established is not None:
                await self._serve(*established)
        finally:
            if counted:
                self._unauthenticated -= 1

    def _connection(self, ws: ServerConnection, channel: EstablishedChannel) -> ControlConnection:
        return ControlConnection(
            ws,
            record=channel.record,
            keys=channel.keys,
            description=channel.description,
            paused=channel.paused,
            host_version=channel.host_version,
            on_frame=self._on_frame,
            clock=self._clock,
        )

    async def _pair(self, ws: ServerConnection, message: dict[str, object], extension_id: str) -> _Established | None:
        channel = await pair_handshake(
            ws,
            message,
            extension_id,
            tickets=self._pairings,
            store=self.store,
            install_id=self.config.install_id,
            client_name=self.config.client_name,
            clock=self._clock,
        )
        if channel is None:
            return None
        ticket = channel.ticket
        assert ticket is not None
        connection = self._connection(ws, channel)
        try:
            await self._send_welcome(connection)
            first = await connection.receive_first()
        except BaseException as exc:
            # No confirmed welcome, no pairing (the deadline, a closed socket, a bad first frame): the
            # extension drops its new key without the welcome, so KAIT drops the new trust too.
            connection.closed.set()
            self._pairings.finish(ticket, PAIRING_STATE_FAILED, PAIRING_ERROR_INTERRUPTED)
            await abandon_pending(self.store, connection.trust_id)
            logger.info("[ConnectorHub] a %s pairing ended before the browser confirmed the welcome", ticket.family)
            if isinstance(exc, ControlClosedError):
                return None
            raise
        return connection, first, ticket

    async def _authenticate(self, ws: ServerConnection, message: dict[str, object], extension_id: str) -> _Established | None:
        channel = await auth_handshake(
            ws, message, extension_id, store=self.store, install_id=self.config.install_id, limiter=self._auth_limiter
        )
        if channel is None:
            return None
        record = channel.record
        connection = self._connection(ws, channel)
        if record.revoked:
            await self._deliver_tombstone(connection)
            return None
        with contextlib.suppress(TrustStoreUnavailableError):
            await self.store.record_auth(
                record.trust_id,
                at=utc_now(),
                extension_version=channel.description.version,
                browser_product=channel.description.browser_product,
            )
        try:
            await self._send_welcome(connection)
        except ControlClosedError:
            return None
        logger.info("[ConnectorHub] browser reconnected (trust %s)", record.trust_id[:6])
        return connection, None, None

    async def _deliver_tombstone(self, connection: ControlConnection) -> None:
        """A trust revoked in KAIT: tell the browser (authenticated) so it deletes its key too."""
        loop = asyncio.get_running_loop()
        connection.revoke_ack = loop.create_future()
        reader = asyncio.create_task(connection.run())
        try:
            try:
                await connection.send({"type": "revoke", "reason": control.REVOKE_FROM_KAIT})
                await asyncio.wait_for(asyncio.shield(connection.revoke_ack), timeout=self.config.revoke_delivery_timeout_s)
            except (TimeoutError, ControlClosedError):
                return
            with contextlib.suppress(TrustStoreUnavailableError):
                await self.store.delete(connection.trust_id)
            logger.info("[ConnectorHub] revocation delivered to the browser (trust %s)", connection.trust_id[:6])
        finally:
            await connection.close(control.CLOSE_NORMAL, "revoked")
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader

    async def _register(self, connection: ControlConnection) -> None:
        previous = self._controls.get(connection.trust_id)
        self._controls[connection.trust_id] = connection
        if previous is not None and previous is not connection:
            await previous.close(control.CLOSE_REPLACED, "replaced by a newer connection")
        await self._notify_changed()

    async def _send_welcome(self, connection: ControlConnection) -> None:
        enabled, reason = await self._policy_state(connection.user_id)
        connection.policy_enabled = enabled
        await connection.send(
            {
                "type": "welcome",
                "protocol": control.CONTROL_PROTOCOL_VERSION,
                "trust_id": connection.trust_id,
                "install_id": self.config.install_id,
                "client_name": self.config.client_name,
                "account_hint": connection.record.account_hint,
                "state": {"connector": {"enabled": enabled, "reason": reason}},
            }
        )

    async def _serve(
        self, connection: ControlConnection, first: dict[str, object] | None = None, ticket: PairingTicket | None = None
    ) -> None:
        """Register a connection whose handshake finished (never earlier) and handle its frames."""
        try:
            await self._register(connection)
            if ticket is not None:
                # "Paired" is reported only now: both sides hold K, the extension answered the welcome
                # and the connection counts (the caller may offer a session at once).
                self._pairings.finish(ticket, PAIRING_STATE_APPROVED, trust_id=connection.trust_id)
                logger.info("[ConnectorHub] paired a %s browser (trust %s)", ticket.family, connection.trust_id[:6])
            if first is not None:
                await self._on_frame(connection, first)
            await connection.run()
        finally:
            if self._controls.get(connection.trust_id) is connection:
                del self._controls[connection.trust_id]
            for session_key, future in list(connection.offers.items()):
                del connection.offers[session_key]
                if not future.done():
                    future.set_exception(ControlClosedError("the control connection closed"))
            if not self._closing:
                await self._notify_changed()

    # ================================================================ frames
    async def _on_frame(self, connection: ControlConnection, inner: dict[str, object]) -> None:
        kind = inner["type"]
        if kind == "ping":
            await connection.send({"type": "pong", "t": inner.get("t")})
        elif kind == "session_accepted":
            self._answer_offer(connection, str(inner["session_key"]), SessionAnswer(accepted=True))
        elif kind == "session_refused":
            message = inner.get("message")
            self._answer_offer(
                connection,
                str(inner["session_key"]),
                SessionAnswer(accepted=False, code=str(inner["code"]), message=message if isinstance(message, str) else ""),
            )
        elif kind == "owner_stop":
            await self._on_owner_stop(connection, inner)
        elif kind == "owner_resume":
            connection.paused = False
            await self._notify_changed()
        elif kind == "revoke":
            await self._on_browser_revoke(connection)
        elif kind == "revoke_ack":
            if connection.revoke_ack is not None and not connection.revoke_ack.done():
                connection.revoke_ack.set_result(None)
        elif kind == "status":
            report = control.parse_status(inner)
            connection.paused = report.paused
            connection.reported_sessions = report.sessions
            connection.file_access = report.file_access
            if report.capabilities:
                connection.capabilities = report.capabilities
            connection.host_ok = report.host_ok
            if report.host_ok is not True:
                # The extension names the helper's version only while the helper answers; a version
                # kept from an earlier answer would be shown next to an unhealthy helper.
                connection.host_version = None
            elif report.host_version:
                connection.host_version = report.host_version
            await self._notify_changed()
        elif kind == "bye":
            await connection.close(control.CLOSE_NORMAL, "bye")

    def _answer_offer(self, connection: ControlConnection, session_key: str, answer: SessionAnswer) -> None:
        future = connection.offers.get(session_key)
        if future is not None and not future.done():
            future.set_result(answer)

    async def _on_owner_stop(self, connection: ControlConnection, inner: dict[str, object]) -> None:
        reason = str(inner["reason"])
        code = {
            control.STOP_POPUP: wire.END_REASON_OWNER_STOP,
            control.STOP_INFOBAR_CANCEL: wire.END_REASON_INFOBAR_CANCEL,
            control.STOP_WORKSPACE_CLOSED: wire.END_REASON_WORKSPACE_CLOSED_BY_OWNER,
        }[reason]
        if inner["scope"] == "all":
            connection.paused = bool(inner["paused"])
            self._sessions.note_stop(connection.trust_id)
            targets = self._sessions.of_trust(connection.trust_id)
        else:
            session = self._sessions.get(connection.trust_id, str(inner["session_key"]))
            targets = [session] if session is not None else []
        for session in targets:
            await self._end_offered_session(session, code=code, notify=False)
        await self._notify_changed()

    async def _on_browser_revoke(self, connection: ControlConnection) -> None:
        """The owner disconnected this browser in the extension popup: forget the trust here too."""
        self._sessions.begin_revocation(connection.trust_id)
        try:
            for session in self._sessions.of_trust(connection.trust_id):
                await self._end_offered_session(session, code=wire.END_REASON_REVOKED, notify=False)
            await self.store.mark_revoked(connection.trust_id, by=REVOKED_BY_BROWSER, at=utc_now())
            await self.store.delete(connection.trust_id)
        except TrustStoreUnavailableError:
            logger.warning("[ConnectorHub] could not delete a trust the browser revoked", exc_info=True)
            await connection.close(1011, "KAIT could not record the revocation")
            return
        finally:
            self._sessions.end_revocation(connection.trust_id)
        with contextlib.suppress(ControlClosedError):
            await connection.send({"type": "revoked"})
        logger.info("[ConnectorHub] the browser revoked its pairing (trust %s)", connection.trust_id[:6])
        await connection.close(control.CLOSE_NORMAL, "revoked")

    # ================================================================ views
    async def trust_views(self, user_id: str) -> list[TrustConnectionView]:
        """This account's trusts on this installation with their live connection state."""
        records = await self.store.list_for_install(self.config.install_id)
        views: list[TrustConnectionView] = []
        for record in records:
            if record.user_id != str(user_id) or record.status == TRUST_STATUS_PENDING:
                continue
            connection = self._controls.get(record.trust_id)
            live = connection is not None and not connection.closed.is_set() and not record.revoked
            views.append(
                TrustConnectionView(
                    trust_id=record.trust_id,
                    user_id=record.user_id,
                    browser_family=record.browser_family,
                    browser_product=record.browser_product,
                    profile_directory=record.profile_directory,
                    status="revoke_pending_delivery" if record.revoked else "active",
                    connected=bool(live and connection.idle_for() <= self.config.control_idle_timeout_s),
                    paused=connection.paused if live else None,
                    reload_required=connection.reload_required if live else None,
                    file_access=connection.file_access if live else None,
                    host_ok=connection.host_ok if live else None,
                    sessions=self._sessions.count(record.trust_id),
                    created_at=record.created_at,
                    last_auth_at=record.last_auth_at,
                    extension_version=record.extension_version,
                    last_seen_s=round(connection.idle_for(), 1) if live else None,
                    preferred_at=record.preferred_at,
                    host_version=connection.host_version if live else None,
                )
            )
        return views

    async def set_preferred_trust(self, trust_id: str, *, user_id: str) -> bool:
        """The owner's default browser (Studio [기본으로]): an active trust of this account only."""
        record = await self.store.get(trust_id)
        if (
            record is None
            or record.user_id != str(user_id)
            or record.install_id != self.config.install_id
            or not record.active
        ):
            return False
        updated = await self.store.mark_preferred(trust_id, at=utc_now())
        if updated is None:
            return False
        await self._notify_changed()
        return True

    def _live_control(self, trust_id: str) -> ControlConnection | None:
        connection = self._controls.get(trust_id)
        return connection if connection is not None and not connection.closed.is_set() else None

    def connected_trust_ids(self, user_id: str) -> list[str]:
        return [
            trust_id
            for trust_id, connection in self._controls.items()
            if connection.user_id == str(user_id) and not connection.closed.is_set() and not connection.record.revoked
        ]

    async def wait_for_connection(self, user_id: str, *, timeout: float, family: str | None = None) -> str | None:
        """The first connected trust of this account (and family), waiting up to ``timeout`` seconds."""

        def pick() -> str | None:
            for trust_id in self.connected_trust_ids(user_id):
                connection = self._controls[trust_id]
                if family is None or connection.record.browser_family == family:
                    return trust_id
            return None

        found = pick()
        if found is not None or timeout <= 0:
            return found
        try:
            async with asyncio.timeout(timeout):
                async with self._changed:
                    while (found := pick()) is None:
                        await self._changed.wait()
        except TimeoutError:
            return pick()
        return found

    # =============================================================== sessions
    async def _policy_state(self, user_id: str) -> tuple[bool, str | None]:
        try:
            allowed = await self._policy_allows(user_id)
        except Exception:
            logger.warning("[ConnectorHub] browser policy could not be read", exc_info=True)
            return False, OFFER_ERROR_POLICY_UNAVAILABLE
        return (True, None) if allowed else (False, OFFER_ERROR_POLICY_DISABLED)

    async def offer_session(
        self,
        trust_id: str,
        *,
        user_id: str,
        ai_label: str = "KAIT",
        method_policy: RelayMethodPolicy | None = None,
    ) -> SessionLease:
        """Offer one data-plane session to a connected, trusted browser; returns once it accepted.

        The caller then waits for ``lease.handle.wait_for_extension`` (the extension builds its
        KAIT window and group, connects the relay and announces the group's tabs).
        """
        connection = self._controls.get(trust_id)
        if connection is None or connection.closed.is_set() or connection.user_id != str(user_id):
            raise SessionOfferError(OFFER_ERROR_NOT_CONNECTED, "the browser is not connected to KAIT")
        marks = self._sessions.interruptions(trust_id)
        record = await self.store.get(trust_id)
        if record is None or not record.active or record.user_id != str(user_id) or self._sessions.revoking(trust_id):
            raise SessionOfferError(OFFER_ERROR_TRUST_REVOKED, "this browser pairing was revoked")
        if connection.paused:
            raise SessionOfferError(OFFER_ERROR_PAUSED, "the owner stopped KAIT in the browser")
        if connection.reload_required:
            raise SessionOfferError(OFFER_ERROR_RELOAD_REQUIRED, "the browser extension must be reloaded")
        enabled, reason = await self._policy_state(str(user_id))
        if not enabled:
            raise SessionOfferError(reason or OFFER_ERROR_POLICY_DISABLED, "the owner's browser policy does not allow user_chrome")
        if self._sessions.count(trust_id) + len(connection.offers) >= self.config.max_sessions_per_trust:
            raise SessionOfferError(OFFER_ERROR_BUSY, "this browser already runs the maximum number of KAIT sessions")
        session_key = new_identifier()
        handle = await self._start_relay(
            RelayConfig(
                allowed_extension_ids=frozenset({record.extension_id}),
                pairing_token=derive_relay_token(connection.base_key, session_key),
                session_key=session_key,
                client_name=self.config.client_name,
                cdp_token_transport="header",
                pairing_timeout_s=self.config.session_start_timeout_s,
                method_policy=method_policy or RelayMethodPolicy(),
            )
        )
        future: asyncio.Future[SessionAnswer] = asyncio.get_running_loop().create_future()
        connection.offers[session_key] = future
        try:
            offer = handle.extension_offer(record.extension_id)
            await connection.send(
                {
                    "type": "session_offer",
                    "session_key": session_key,
                    "relay": offer.ws_url,
                    "ai_label": control.sanitize_ai_label(ai_label),
                    "expires_in_s": int(self.config.session_offer_timeout_s),
                }
            )
            answer = await asyncio.wait_for(asyncio.shield(future), timeout=self.config.session_offer_timeout_s)
        except TimeoutError as exc:
            await handle.close("the browser did not answer the session offer", code=wire.END_REASON_PAIRING_EXPIRED)
            raise SessionOfferError(OFFER_ERROR_TIMEOUT, "the browser did not answer the session offer in time") from exc
        except ControlClosedError as exc:
            if self._sessions.interruptions(trust_id).revocations != marks.revocations:  # closed by a revocation
                await handle.close("this browser pairing was revoked", code=wire.END_REASON_REVOKED)
                raise SessionOfferError(OFFER_ERROR_TRUST_REVOKED, "this browser pairing was revoked") from exc
            await handle.close("the browser disconnected before answering", code=wire.END_REASON_EXTENSION_DISCONNECTED)
            raise SessionOfferError(OFFER_ERROR_NOT_CONNECTED, "the browser disconnected before answering") from exc
        except BaseException:
            await handle.close("the session offer was abandoned", code=wire.END_REASON_CLOSED_BY_KAIT)
            raise
        finally:
            connection.offers.pop(session_key, None)
        if not answer.accepted:
            await handle.close("the browser refused the session", code=wire.END_REASON_CLOSED_BY_KAIT)
            code = answer.code or ""
            mapped = {
                control.REFUSAL_PAUSED_BY_OWNER: OFFER_ERROR_PAUSED,
                control.REFUSAL_RELOAD_REQUIRED: OFFER_ERROR_RELOAD_REQUIRED,
                control.REFUSAL_BUSY: OFFER_ERROR_BUSY,
                control.REFUSAL_REVOKE_PENDING: OFFER_ERROR_TRUST_REVOKED,
            }.get(code, OFFER_ERROR_REFUSED)
            raise SessionOfferError(mapped, f"the browser refused the session ({code})", refusal_code=code or None)
        try:
            refusal = await self._interrupted_while_offered(trust_id, connection, marks.stops)
        except BaseException:
            await handle.close("the session offer was abandoned", code=wire.END_REASON_CLOSED_BY_KAIT)
            raise
        if refusal is not None:
            code, message, end_code = refusal
            await handle.close(message, code=end_code)
            raise SessionOfferError(code, message)
        # No await between that check and the ledger entry: a Stop or revocation handled from here on
        # finds the session in the ledger and ends it.
        session = OfferedSession(session_key=session_key, trust_id=trust_id, user_id=str(user_id), handle=handle)
        self._sessions.add(session)
        session.watch_task = self._spawn(self._watch_session(session), name="connector-hub-session")
        await self._notify_changed()
        return SessionLease(session_key=session_key, trust_id=trust_id, browser_family=record.browser_family, handle=handle)

    async def _interrupted_while_offered(
        self, trust_id: str, offering: ControlConnection, stops_before: int
    ) -> tuple[str, str, str] | None:
        """Did the owner stop KAIT, or was the trust revoked, while the browser set the offer up?

        Stops count even when "Allow again" followed. A revocation counts when it was in progress
        before the store read, began during it (its write may not be visible to that read yet), or
        is visible in the store.
        """
        revocations = self._sessions.interruptions(trust_id).revocations
        revoked = self._sessions.revoking(trust_id)
        if not revoked:
            current = await self.store.get(trust_id)
            revoked = (
                current is None
                or not current.active
                or self._sessions.revoking(trust_id)
                or self._sessions.interruptions(trust_id).revocations != revocations
            )
        if revoked:
            return OFFER_ERROR_TRUST_REVOKED, "this browser pairing was revoked", wire.END_REASON_REVOKED
        live = self._live_control(trust_id)
        if (
            self._sessions.interruptions(trust_id).stops != stops_before
            or offering.paused
            or (live is not None and live.paused)
        ):
            return OFFER_ERROR_PAUSED, "the owner stopped KAIT in the browser", wire.END_REASON_OWNER_STOP
        return None

    async def _send_session_end(self, session: OfferedSession, code: str | None) -> None:
        """Tell the browser over the trust's live control connection, if any (the relay closes anyway)."""
        connection = self._live_control(session.trust_id)
        if connection is None:
            return
        reason = {
            wire.END_REASON_POLICY_DISABLED: control.SESSION_END_POLICY_DISABLED,
            wire.END_REASON_REVOKED: control.SESSION_END_REVOKED,
        }.get(code or "", control.SESSION_END_SESSION_ENDED)
        with contextlib.suppress(ControlClosedError):
            await connection.send({"type": "session_end", "session_key": session.session_key, "reason": reason})

    async def _watch_session(self, session: OfferedSession) -> None:
        await session.handle.wait_closed()
        code = session.handle.end_reason_code
        if not session.ended and code not in wire.EXTENSION_BYE_REASONS:
            await self._send_session_end(session, code)
        session.ended = True
        self._sessions.discard(session)
        await self._notify_changed()

    async def _end_offered_session(self, session: OfferedSession, *, code: str, notify: bool) -> None:
        """End one session now: KAIT closes its relay whether or not the browser hears about it."""
        if session.ended:
            return
        session.ended = True
        if notify:
            await self._send_session_end(session, code)
        self._sessions.discard(session)
        with contextlib.suppress(Exception):
            await session.handle.close(f"session ended ({code})", code=code)

    async def end_session(self, session_key: str, *, code: str = wire.END_REASON_SESSION_ENDED) -> bool:
        session = self._sessions.find(session_key)
        if session is None:
            return False
        await self._end_offered_session(session, code=code, notify=True)
        return True

    # ============================================================== revocation
    async def revoke_trust(self, trust_id: str, *, user_id: str, by: str = REVOKED_BY_STUDIO) -> RevokeResult:
        """Revoke now (store status), end its sessions, then try to deliver it to the browser."""
        record = await self.store.get(trust_id)
        if record is None or record.user_id != str(user_id) or record.status == TRUST_STATUS_PENDING:
            return RevokeResult(revoked=False, delivered_to_browser=False, sessions_ended=0)
        # Marked before the store write: an offer being answered right now cannot slip past it.
        self._sessions.begin_revocation(trust_id)
        try:
            return await self._revoke_owned_trust(trust_id, by=by)
        finally:
            self._sessions.end_revocation(trust_id)

    async def _revoke_owned_trust(self, trust_id: str, *, by: str) -> RevokeResult:
        await self.store.mark_revoked(trust_id, by=by, at=utc_now())
        # Effective at once, delivered or not: every live session of the trust ends here and now,
        # including sessions whose offering control connection is already gone.
        ended = 0
        for session in self._sessions.of_trust(trust_id):
            if not session.ended:
                await self._end_offered_session(session, code=wire.END_REASON_REVOKED, notify=True)
                ended += 1
        connection = self._live_control(trust_id)
        delivered = False
        if connection is not None:
            connection.record = await self.store.get(trust_id) or connection.record
            loop = asyncio.get_running_loop()
            connection.revoke_ack = loop.create_future()
            try:
                await connection.send({"type": "revoke", "reason": control.REVOKE_FROM_KAIT})
                await asyncio.wait_for(asyncio.shield(connection.revoke_ack), timeout=self.config.revoke_delivery_timeout_s)
                delivered = True
            except (TimeoutError, ControlClosedError):
                delivered = False
            if delivered:
                with contextlib.suppress(TrustStoreUnavailableError):
                    await self.store.delete(trust_id)
            await connection.close(control.CLOSE_NORMAL, "revoked")
            if self._controls.get(trust_id) is connection:
                del self._controls[trust_id]
        await self._notify_changed()
        logger.info("[ConnectorHub] trust %s revoked by %s (delivered=%s)", trust_id[:6], by, delivered)
        return RevokeResult(revoked=True, delivered_to_browser=delivered, sessions_ended=ended)

    # ================================================================ monitor
    async def _monitor(self) -> None:
        last_heartbeat = self._clock()
        while not self._closing:
            await asyncio.sleep(self.config.monitor_interval_s)
            now = self._clock()
            self._pairings.expire()
            for connection in list(self._controls.values()):
                if connection.idle_for() > self.config.control_idle_timeout_s:
                    logger.info("[ConnectorHub] browser stopped answering (trust %s)", connection.trust_id[:6])
                    await connection.close(control.CLOSE_TIMEOUT, "heartbeat timeout")
            if now - self._last_policy_check >= self.config.policy_recheck_s:
                self._last_policy_check = now
                await self._recheck_policy()
            if self._endpoint is not None and now - last_heartbeat >= self.config.endpoint_heartbeat_s:
                last_heartbeat = now
                try:
                    self._endpoint.write()
                except OSError:
                    logger.warning("[ConnectorHub] endpoint heartbeat failed", exc_info=True)

    async def _recheck_policy(self) -> None:
        """Defense in depth behind the tool gate: a switched-off runtime ends live sessions within 20 s.

        Checked per account over every control connection and every live session, so a session whose
        offering connection dropped (and was replaced, or not yet) is ended too.
        """
        users = {connection.user_id for connection in self._controls.values()} | self._sessions.user_ids()
        for user_id in users:
            try:
                allowed = await self._policy_allows(user_id)
            except Exception:
                # Unknown is not "off": the gate itself refuses new operations; keep sessions.
                logger.warning("[ConnectorHub] browser policy recheck failed", exc_info=True)
                continue
            for connection in [item for item in self._controls.values() if item.user_id == user_id]:
                if connection.policy_enabled is allowed:
                    continue
                connection.policy_enabled = allowed
                with contextlib.suppress(ControlClosedError):
                    await connection.send(
                        {
                            "type": "state",
                            "connector": {"enabled": allowed, "reason": None if allowed else OFFER_ERROR_POLICY_DISABLED},
                        }
                    )
            if not allowed:
                for session in self._sessions.of_user(user_id):
                    await self._end_offered_session(session, code=wire.END_REASON_POLICY_DISABLED, notify=True)


__all__ = [
    "OFFER_ERROR_BUSY",
    "OFFER_ERROR_NOT_CONNECTED",
    "OFFER_ERROR_PAUSED",
    "OFFER_ERROR_POLICY_DISABLED",
    "OFFER_ERROR_POLICY_UNAVAILABLE",
    "OFFER_ERROR_REFUSED",
    "OFFER_ERROR_RELOAD_REQUIRED",
    "OFFER_ERROR_TIMEOUT",
    "OFFER_ERROR_TRUST_REVOKED",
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
    "ConnectorHub",
    "HubConfig",
    "PairingOutcome",
    "PairingStart",
    "PolicyCheck",
    "RevokeResult",
    "SessionLease",
    "TrustConnectionView",
]
