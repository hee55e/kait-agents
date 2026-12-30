"""One authenticated control connection between the connector hub and one trusted browser profile.

Everything on this connection after authentication travels in MAC envelopes
(``connector_crypto.seal_frame`` / ``open_frame``) with one sequence counter per direction. A frame
whose sequence or MAC does not verify ends the connection with 4401 before anything inside it is
parsed; a verified frame that is not a valid protocol-2 frame ends it with 4400. The hub owns what
the frames mean (``hub.py``); this class owns ordering, integrity and liveness.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from . import hub_protocol as control
from .connector_crypto import ChannelKeys, EnvelopeError, open_frame, seal_frame
from .trust_store import TrustRecord

logger = logging.getLogger("kait.user_chrome_relay.hub")

FrameHandler = Callable[["ControlConnection", dict[str, object]], Awaitable[None]]


class ControlClosedError(ConnectionError):
    """The control connection is gone; the frame was not delivered."""


@dataclass(frozen=True, slots=True)
class SessionAnswer:
    accepted: bool
    code: str | None = None
    message: str = ""


class ControlConnection:
    def __init__(
        self,
        ws: ServerConnection,
        *,
        record: TrustRecord,
        keys: ChannelKeys,
        description: control.ExtensionDescription,
        paused: bool,
        host_version: str | None,
        on_frame: FrameHandler,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ws = ws
        self.record = record
        self._keys = keys
        self.description = description
        self.paused = paused
        self.host_version = host_version
        self.file_access = description.file_access
        self.capabilities = description.capabilities
        self.host_ok: bool | None = None
        self.reported_sessions: tuple[tuple[str, int], ...] = ()
        self._on_frame = on_frame
        self._clock = clock
        self.last_seen = clock()
        self.connected_at = clock()
        self._send_sequence = 0
        self._receive_sequence = 0
        self._send_lock = asyncio.Lock()
        # Offers not yet answered belong to this connection (they die with it). Accepted sessions
        # do not: they outlive it and live in the hub's ``hub_sessions.SessionLedger``.
        self.offers: dict[str, asyncio.Future[SessionAnswer]] = {}
        self.revoke_ack: asyncio.Future[None] | None = None
        self.closed = asyncio.Event()
        self.close_code: int | None = None
        self.policy_enabled: bool | None = None

    # ------------------------------------------------------------------ identity
    @property
    def trust_id(self) -> str:
        return self.record.trust_id

    @property
    def user_id(self) -> str:
        return self.record.user_id

    @property
    def base_key(self) -> bytes:
        """Base of the relay-token derivation for sessions offered on this connection."""
        return self._keys.base

    @property
    def reload_required(self) -> bool:
        return not control.REQUIRED_EXTENSION_CAPABILITIES.issubset(self.capabilities)

    def idle_for(self) -> float:
        return self._clock() - self.last_seen

    # ------------------------------------------------------------------ outbound
    async def send(self, inner: dict[str, object]) -> None:
        if self.closed.is_set():
            raise ControlClosedError("the control connection is closed")
        async with self._send_lock:
            self._send_sequence += 1
            text = seal_frame(self._keys.host_to_extension, self._send_sequence, inner)
            try:
                await self.ws.send(text)
            except ConnectionClosed as exc:
                self.closed.set()
                raise ControlClosedError("the control connection is closed") from exc

    async def close(self, code: int, reason: str) -> None:
        if self.close_code is None:
            self.close_code = code
        self.closed.set()
        with contextlib.suppress(ConnectionClosed, OSError, RuntimeError):
            await self.ws.close(code, reason[:120])

    # ------------------------------------------------------------------- inbound
    async def _accept(self, raw: str | bytes) -> dict[str, object] | None:
        """Verify one received frame (sequence and MAC first, then its shape); None after closing."""
        self.last_seen = self._clock()
        try:
            envelope = control.decode_envelope(raw)
            inner = open_frame(self._keys.extension_to_host, self._receive_sequence + 1, envelope)
        except (EnvelopeError, control.ControlProtocolError):
            logger.warning("[ConnectorHub] control frame failed its integrity check; closing (trust %s)", self.trust_id[:6])
            await self.close(control.CLOSE_AUTH, "control frame integrity check failed")
            return None
        self._receive_sequence += 1
        try:
            control.validate_extension_inner(inner)
        except control.ControlProtocolError as exc:
            logger.warning("[ConnectorHub] invalid control frame from trust %s: %s", self.trust_id[:6], exc)
            await self.close(control.CLOSE_PROTOCOL, "invalid control frame")
            return None
        return inner

    async def receive_first(self) -> dict[str, object]:
        """The extension's first frame after the welcome: its proof that the welcome arrived.

        The extension keeps a new pairing only if the welcome reaches it, and answers it at once
        (``status``); the hub counts a pairing only when that answer verifies. The caller hands the
        frame to the hub's frame handler once the connection is registered.
        """
        try:
            raw = await self.ws.recv()
        except ConnectionClosed as exc:
            self.closed.set()
            raise ControlClosedError("the browser closed the connection before confirming the welcome") from exc
        inner = await self._accept(raw)
        if inner is None:
            raise ControlClosedError("the browser's first control frame did not verify")
        return inner

    async def run(self) -> None:
        """Read frames until the connection ends; the hub handles each verified frame."""
        try:
            async for raw in self.ws:
                if self.closed.is_set():
                    break
                inner = await self._accept(raw)
                if inner is None:
                    return
                await self._on_frame(self, inner)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()
            if self.close_code is None and self.ws.close_code is not None:
                self.close_code = self.ws.close_code
            for future in self.offers.values():
                if not future.done():
                    future.set_exception(ControlClosedError("the control connection closed before the browser answered"))
            if self.revoke_ack is not None and not self.revoke_ack.done():
                self.revoke_ack.set_exception(ControlClosedError("the control connection closed"))


__all__ = ["ControlClosedError", "ControlConnection", "SessionAnswer"]
