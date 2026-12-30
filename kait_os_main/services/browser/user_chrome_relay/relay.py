"""Local relay that exposes a user's shared Chrome tabs as a CDP browser endpoint.

Topology::

    Browser-Use (cdp_use)  --CDP WS-->  relay (127.0.0.1:ephemeral)  <--WS--  extension service worker
                                                                                  |
                                                                             chrome.debugger (tabs the user shared)

The relay emulates the browser-level CDP target (``Target.*``,
``Browser.getVersion``) because ``chrome.debugger`` only exposes tab targets,
maps client-visible session ids onto ``(tabId, childSessionId)`` routes and
forwards everything else. Anything it cannot perform faithfully is answered
with an explicit CDP error; nothing is acknowledged with a fabricated success.

Security properties (see tests in ``test_user_chrome_relay_contract.py``):

* binds ``127.0.0.1`` only, ephemeral port, ``Host`` header allow-list
  (DNS-rebinding defence);
* extension: ``Origin`` must be ``chrome-extension://<pinned id>`` (the connector hub pins
  exactly the trust's extension id), ``hello`` must speak protocol 2 (else 4400) and carry the
  offer's session key and the session token, compared with ``hmac.compare_digest`` (else 4401).
  The hub derives that token from its authenticated control connection and the extension derives
  the same value; it is never transmitted. It is consumed on first success and the session is
  burned after ``max_failed_auth_attempts`` bad attempts;
* CDP client: separate capability token, any ``Origin`` header is refused so
  web pages cannot reach the endpoint;
* single extension and single CDP client per pairing;
* bounded outbound queues, bounded in-flight requests, per-request timeouts;
* no logging of tokens, CDP params/results, cookies or URLs;
* every end of a session carries a typed ``end_reason_code`` (``protocol.END_REASON_*``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hmac
import http
import json
import logging
import secrets
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from . import protocol as wire
from .errors import (
    CDP_INVALID_PARAMS,
    CDP_INVALID_REQUEST,
    CDP_METHOD_NOT_FOUND,
    CDP_PARSE_ERROR,
    CDP_SERVER_ERROR,
    CDP_SESSION_NOT_FOUND,
    CdpError,
    ExtensionConnectTimeoutError,
    RelayClosedError,
)
from .model import DetachNotice, SharedTab, SharedTabSnapshot, TargetModel, matches_target_filter
from .policy import EXTENSION_ID_PATTERN, RelayConfig, tab_method_refusal

logger = logging.getLogger("kait.user_chrome_relay")
# websockets logs frame payloads at DEBUG. Pin its logger so a process-wide
# DEBUG configuration can never write pairing tokens or page data to logs.
_transport_logger = logging.getLogger("kait.user_chrome_relay.transport")
_transport_logger.setLevel(logging.WARNING)

_LOOPBACK_HOST = "127.0.0.1"
_CDP_PREFIX = "cdp"
_PROTOCOL_VERSION_STRING = "1.3"
_MAX_METHOD_CHARS = 128
_REATTACH_DELAY_S = 0.2

STATE_WAITING = "waiting_for_extension"
STATE_CONNECTED = "extension_connected"
STATE_READY = "ready"
STATE_CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class ExtensionInfo:
    extension_id: str | None
    extension_version: str
    product: str
    user_agent: str
    #: The owner's option in the extension: may KAIT close tabs the owner shared?
    #: (Tabs KAIT opened in its group are always closable.)
    allow_close_shared_tabs: bool
    #: Whether the extension may read local files (contract C3); None when not reported.
    file_access: bool | None = None
    #: The brand the extension reports (``chrome``/``edge``/``chromium``); "" when not reported.
    browser_family: str = ""
    #: The chrome.* APIs the extension's service worker has.
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtensionOffer:
    """What the hub's ``session_offer`` tells the extension: where to connect, which session.

    Holds no secret: the session token is derived on both sides and never sent.
    """

    ws_url: str
    session_key: str


class _StaleClientError(Exception):
    """An emulated command outlived the CDP client connection that issued it."""


class _Outbox:
    """Ordered, bounded writer for one WebSocket connection."""

    _CLOSE = object()

    def __init__(
        self,
        connection: ServerConnection,
        *,
        label: str,
        max_messages: int,
        max_bytes: int,
        on_overflow: Callable[[], None],
    ) -> None:
        self._connection = connection
        self._label = label
        self._max_messages = max_messages
        self._max_bytes = max_bytes
        self._on_overflow = on_overflow
        self._queue: deque[object] = deque()
        self._queued_bytes = 0
        self._wakeup = asyncio.Event()
        self._accepting = True
        self._close_args: tuple[int, str] | None = None
        self._task = asyncio.get_running_loop().create_task(self._run(), name=f"user-chrome-relay-{label}-writer")

    @property
    def accepting(self) -> bool:
        return self._accepting

    def send(self, payload: dict[str, Any]) -> bool:
        if not self._accepting:
            return False
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except UnicodeEncodeError:
            # Lone surrogates (valid in JS strings) cannot be UTF-8 encoded raw;
            # the escaped JSON form carries exactly the same string value.
            data = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        size = len(data)
        if len(self._queue) >= self._max_messages or self._queued_bytes + size > self._max_bytes:
            logger.warning("[UserChromeRelay] %s outbound queue overflow; closing connection", self._label)
            self._accepting = False
            self._queue.clear()
            self._queued_bytes = 0
            self._close_args = (wire.CLOSE_BACKPRESSURE, "relay outbound queue overflow")
            self._wakeup.set()
            self._on_overflow()
            return False
        self._queue.append(data)
        self._queued_bytes += size
        self._wakeup.set()
        return True

    def close_after_flush(self, code: int, reason: str) -> None:
        if self._close_args is None:
            self._close_args = (code, reason[:120])
        self._accepting = False
        self._wakeup.set()

    async def wait_closed(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout)
        except TimeoutError:
            logger.warning("[UserChromeRelay] %s writer did not flush within %.1fs", self._label, timeout)
            self._task.cancel()
        except asyncio.CancelledError:
            if not self._task.cancelled():
                raise

    async def _run(self) -> None:
        try:
            while True:
                while self._queue:
                    data = self._queue.popleft()
                    assert isinstance(data, bytes)
                    self._queued_bytes -= len(data)
                    await self._connection.send(data, text=True)
                if self._close_args is not None and not self._queue:
                    code, reason = self._close_args
                    await self._connection.close(code, reason)
                    return
                self._wakeup.clear()
                if self._queue or self._close_args is not None:
                    continue
                await self._wakeup.wait()
        except ConnectionClosed:
            logger.debug("[UserChromeRelay] %s connection closed while writing", self._label)
        except Exception:
            # Never let a writer die silently: report, stop accepting, drop the
            # connection so both peers observe the failure, and notify the owner.
            logger.exception("[UserChromeRelay] %s writer failed; closing connection", self._label)
            self._accepting = False
            self._on_overflow()
            with contextlib.suppress(ConnectionClosed):
                await self._connection.close(1011, "relay writer failure")
        finally:
            self._accepting = False
            self._queue.clear()
            self._queued_bytes = 0


@dataclass(slots=True)
class _Pending:
    op: str
    on_done: Callable[[dict[str, Any] | None, CdpError | None], None]
    timer: asyncio.TimerHandle
    tab_id: int | None
    # CDP client generation for client-originated commands; None for relay-internal ops.
    client_generation: int | None


class UserChromeRelay:
    """One pairing between a KAIT CDP client and a user's Chrome extension."""

    def __init__(self, config: RelayConfig) -> None:
        self.config = config
        self._pairing_token: str | None = config.pairing_token or secrets.token_urlsafe(32)
        self._session_key = config.session_key or secrets.token_urlsafe(16)
        self._cdp_token = secrets.token_urlsafe(32)
        self._model = TargetModel(browser_target_id=secrets.token_hex(16).upper())
        self._state = STATE_WAITING
        self._closed_reason: str | None = None
        self._end_reason_code: str | None = None
        self._failed_auth_attempts = 0
        self._server: Server | None = None
        self._port: int | None = None
        self._extension_conn: ServerConnection | None = None
        self._extension_outbox: _Outbox | None = None
        self._extension_hello: wire.ExtensionHello | None = None
        self._extension_id: str | None = None
        self._extension_policy: dict[str, bool] = {}
        self._extension_last_seen = 0.0
        self._client_conn: ServerConnection | None = None
        self._client_outbox: _Outbox | None = None
        self._client_generation = 0
        self._client_inflight = 0
        self._client_tasks: set[asyncio.Task[Any]] = set()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._pending: dict[int, _Pending] = {}
        self._next_request_id = 0
        self._tab_locks: dict[int, asyncio.Lock] = {}
        self._ready_or_closed = asyncio.Event()
        self._closed = asyncio.Event()
        self._diagnostics: deque[str] = deque(maxlen=100)
        self._security_warnings: list[str] = []
        self._expiry_handle: asyncio.TimerHandle | None = None
        if config.allowed_extension_ids is None:
            self._security_warnings.append(
                "allowed_extension_ids is not pinned: any chrome-extension:// origin holding the token may pair"
            )

    # ================================================================ lifecycle
    async def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("relay already started")
        self._server = await serve(
            self._handle_connection,
            _LOOPBACK_HOST,
            0,
            process_request=self._process_request,
            server_header=None,
            compression=None,
            max_size=self.config.max_message_bytes,
            max_queue=64,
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
            raise RuntimeError("relay must listen on exactly one loopback socket")
        self._port = int(sockets[0].getsockname()[1])
        loop = asyncio.get_running_loop()
        self._expiry_handle = loop.call_later(self.config.pairing_timeout_s, self._expire_pairing)
        self._spawn_background(self._heartbeat_monitor(), name="user-chrome-relay-heartbeat")
        logger.info("[UserChromeRelay] listening on loopback port %s", self._port)

    async def close(self, reason: str = "closed by KAIT", *, code: str = wire.END_REASON_CLOSED_BY_KAIT) -> None:
        self._end_pairing(reason, code=code)
        await self._shutdown_transport()

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def _shutdown_transport(self) -> None:
        outboxes = [box for box in (self._client_outbox, self._extension_outbox) if box is not None]
        for box in outboxes:
            await box.wait_closed(timeout=5.0)
        for task in list(self._background_tasks | self._client_tasks):
            if task is not asyncio.current_task():
                task.cancel()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def _expire_pairing(self) -> None:
        if self._state in (STATE_WAITING, STATE_CONNECTED):
            self._end_pairing(
                "the browser extension did not start the offered session in time", code=wire.END_REASON_PAIRING_EXPIRED
            )
            self._spawn_background(self._shutdown_transport(), name="user-chrome-relay-expire")

    def _end_pairing(self, reason: str, *, code: str) -> None:
        if self._state == STATE_CLOSED:
            return
        if code not in wire.END_REASON_CODES:
            code = wire.END_REASON_INTERNAL_ERROR
        logger.info("[UserChromeRelay] session ended (%s)", code)
        self._state = STATE_CLOSED
        self._closed_reason = reason
        self._end_reason_code = code
        self._pairing_token = None
        if self._expiry_handle is not None:
            self._expiry_handle.cancel()
        ended = CdpError(CDP_SERVER_ERROR, f"KAIT user Chrome relay: the browser connection ended ({reason})")
        for request_id in list(self._pending):
            self._fail_pending(request_id, ended)
        if self._client_outbox is not None:
            for tab in self._model.tabs():
                self._emit_detach_notice(self._model.drop_tab_sessions(tab))
                if self._model.discover:
                    self._emit("Target.targetDestroyed", {"targetId": tab.target_id})
            self._client_outbox.close_after_flush(wire.CLOSE_GOING_AWAY, f"browser connection ended: {reason}")
        for task in list(self._client_tasks):
            task.cancel()
        if self._extension_outbox is not None:
            self._extension_outbox.send({"type": "shutdown", "reason": reason[:200], "code": code})
            self._extension_outbox.close_after_flush(wire.CLOSE_NORMAL, "session ended")
        self._ready_or_closed.set()
        self._closed.set()

    def _spawn_background(self, coro: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coro, name=name)  # type: ignore[arg-type]
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _diagnostic(self, summary: str, detail: str | None = None) -> None:
        """Record a relay warning for the owner.

        Only the relay-authored ``summary`` is logged. ``detail`` (Chrome or
        extension error text, which can contain page URLs) is kept in the
        in-memory ``diagnostics()`` list only.
        """
        self._diagnostics.append(f"{summary}: {detail}" if detail else summary)
        logger.warning("[UserChromeRelay] %s", summary)

    async def _heartbeat_monitor(self) -> None:
        loop = asyncio.get_running_loop()
        interval = max(0.05, min(5.0, self.config.extension_heartbeat_timeout_s / 4))
        while self._state != STATE_CLOSED:
            await asyncio.sleep(interval)
            if self._state in (STATE_CONNECTED, STATE_READY):
                idle = loop.time() - self._extension_last_seen
                if idle > self.config.extension_heartbeat_timeout_s:
                    self._end_pairing(
                        "the browser extension stopped sending heartbeats", code=wire.END_REASON_HEARTBEAT_LOST
                    )
                    await self._shutdown_transport()
                    return

    # ============================================================ public views
    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("relay not started")
        return self._port

    @property
    def state(self) -> str:
        return self._state

    @property
    def closed_reason(self) -> str | None:
        return self._closed_reason

    @property
    def end_reason_code(self) -> str | None:
        """Why the session ended, as one of ``protocol.END_REASON_CODES`` (None while open)."""
        return self._end_reason_code

    @property
    def session_key(self) -> str:
        return self._session_key

    @property
    def cdp_http_url(self) -> str:
        if self.config.cdp_token_transport == "path":
            return f"http://{_LOOPBACK_HOST}:{self.port}/{_CDP_PREFIX}/{self._cdp_token}"
        return f"http://{_LOOPBACK_HOST}:{self.port}/{_CDP_PREFIX}"

    @property
    def cdp_headers(self) -> dict[str, str]:
        if self.config.cdp_token_transport == "header":
            return {"Authorization": f"Bearer {self._cdp_token}"}
        return {}

    @property
    def extension_ws_url(self) -> str:
        return f"ws://{_LOOPBACK_HOST}:{self.port}{wire.EXTENSION_WS_PATH}"

    def extension_offer(self, extension_id: str) -> ExtensionOffer:
        """Where the extension of ``extension_id`` connects for this session (no secrets)."""
        if not EXTENSION_ID_PATTERN.fullmatch(extension_id or ""):
            raise ValueError("extension_id must be a 32 character Chrome extension id")
        allowed = self.config.allowed_extension_ids
        if allowed is not None and extension_id not in allowed:
            raise ValueError("extension_id is not in allowed_extension_ids")
        if self._state == STATE_CLOSED:
            raise RelayClosedError(self._closed_reason or "closed", code=self._end_reason_code)
        if self._pairing_token is None or self._state != STATE_WAITING:
            raise RuntimeError("the session has already been claimed")
        return ExtensionOffer(ws_url=self.extension_ws_url, session_key=self._session_key)

    def shared_tabs(self) -> list[SharedTabSnapshot]:
        return self._model.snapshot()

    def extension_info(self) -> ExtensionInfo | None:
        hello = self._extension_hello
        if hello is None:
            return None
        return ExtensionInfo(
            extension_id=self._extension_id,
            extension_version=hello.extension_version,
            product=hello.product,
            user_agent=hello.user_agent,
            allow_close_shared_tabs=bool(self._extension_policy.get("allowCloseSharedTabs", False)),
            file_access=hello.file_access,
            browser_family=hello.browser_family,
            capabilities=hello.capabilities,
        )

    def diagnostics(self) -> list[str]:
        return list(self._diagnostics)

    def security_warnings(self) -> list[str]:
        return list(self._security_warnings)

    async def wait_for_extension(self, timeout: float) -> ExtensionInfo:
        if self._state != STATE_READY:
            try:
                await asyncio.wait_for(self._ready_or_closed.wait(), timeout=timeout)
            except TimeoutError as exc:
                raise ExtensionConnectTimeoutError(
                    f"the KAIT Browser Connector extension did not start the session within {timeout:.0f}s"
                ) from exc
        if self._state == STATE_CLOSED:
            raise RelayClosedError(self._closed_reason or "closed", code=self._end_reason_code)
        info = self.extension_info()
        assert info is not None
        return info

    # ============================================================ HTTP gate
    def _allowed_host(self, host: str | None) -> bool:
        return host in (f"{_LOOPBACK_HOST}:{self._port}", f"localhost:{self._port}")

    def _extension_origin_allowed(self, origin: str | None) -> bool:
        if not origin or not origin.startswith("chrome-extension://"):
            return False
        extension_id = origin.removeprefix("chrome-extension://")
        if not EXTENSION_ID_PATTERN.fullmatch(extension_id):
            return False
        allowed = self.config.allowed_extension_ids
        return allowed is None or extension_id in allowed

    def _token_equals(self, expected: str | None, provided: str | None) -> bool:
        if expected is None or provided is None:
            return False
        return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))

    def _classify_cdp_path(self, path: str, headers: Headers) -> str | None:
        """Return 'version' / 'browser_ws' for authenticated CDP paths, else None."""
        parts = path.split("/")
        if len(parts) < 2 or parts[0] != "" or parts[1] != _CDP_PREFIX:
            return None
        rest = parts[2:]
        if self.config.cdp_token_transport == "path":
            if not rest or not self._token_equals(self._cdp_token, rest[0]):
                return None
            rest = rest[1:]
        else:
            authorization = headers.get("Authorization") or ""
            scheme, _, credential = authorization.partition(" ")
            if scheme.lower() != "bearer" or not self._token_equals(self._cdp_token, credential.strip()):
                return None
        if rest == ["json", "version"]:
            return "version"
        if len(rest) == 3 and rest[:2] == ["devtools", "browser"] and rest[2] == self._model.browser_target_id:
            return "browser_ws"
        return None

    @staticmethod
    def _is_websocket_upgrade(headers: Headers) -> bool:
        return (headers.get("Upgrade") or "").lower() == "websocket"

    @staticmethod
    def _json_response(status: int, payload: dict[str, Any]) -> Response:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = Headers(
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("Connection", "close"),
            ]
        )
        return Response(status, http.HTTPStatus(status).phrase, headers, body)

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        headers = request.headers
        if not self._allowed_host(headers.get("Host")):
            return self._json_response(403, {"error": "forbidden host"})
        path = urlsplit(request.path).path
        if path == wire.EXTENSION_WS_PATH:
            if not self._extension_origin_allowed(headers.get("Origin")):
                return self._json_response(403, {"error": "forbidden origin"})
            if self._state == STATE_CLOSED:
                return self._json_response(410, {"error": "session closed"})
            if self._state != STATE_WAITING or self._extension_conn is not None:
                return self._json_response(409, {"error": "session already claimed"})
            if not self._is_websocket_upgrade(headers):
                return self._json_response(426, {"error": "websocket upgrade required"})
            return None
        kind = self._classify_cdp_path(path, headers)
        if kind is None:
            return self._json_response(404, {"error": "not found"})
        if headers.get("Origin") is not None:
            return self._json_response(403, {"error": "browser origins may not use the CDP endpoint"})
        if self._state == STATE_CLOSED:
            return self._json_response(410, {"error": f"session closed: {self._end_reason_code}"})
        if self._state != STATE_READY:
            return self._json_response(503, {"error": "the KAIT Browser Connector extension has not started the session"})
        if kind == "version":
            if self._is_websocket_upgrade(headers):
                return self._json_response(400, {"error": "use webSocketDebuggerUrl for WebSocket connections"})
            hello = self._extension_hello
            assert hello is not None
            return self._json_response(
                200,
                {
                    "Browser": hello.product,
                    "Protocol-Version": _PROTOCOL_VERSION_STRING,
                    "User-Agent": hello.user_agent,
                    "webSocketDebuggerUrl": self._browser_ws_url(),
                },
            )
        if self._client_conn is not None:
            return self._json_response(409, {"error": "another CDP client is already connected"})
        if not self._is_websocket_upgrade(headers):
            return self._json_response(426, {"error": "websocket upgrade required"})
        return None

    def _browser_ws_url(self) -> str:
        base = f"ws://{_LOOPBACK_HOST}:{self.port}/{_CDP_PREFIX}"
        if self.config.cdp_token_transport == "path":
            base = f"{base}/{self._cdp_token}"
        return f"{base}/devtools/browser/{self._model.browser_target_id}"

    async def _handle_connection(self, connection: ServerConnection) -> None:
        request = connection.request
        assert request is not None
        path = urlsplit(request.path).path
        if path == wire.EXTENSION_WS_PATH:
            await self._serve_extension(connection)
        else:
            await self._serve_client(connection)

    # ======================================================= extension side
    async def _serve_extension(self, connection: ServerConnection) -> None:
        if self._state != STATE_WAITING or self._extension_conn is not None:
            await connection.close(wire.CLOSE_CONFLICT, "session already claimed")
            return
        self._extension_conn = connection
        authenticated = False
        try:
            try:
                raw = await asyncio.wait_for(connection.recv(), timeout=self.config.hello_timeout_s)
            except TimeoutError:
                await connection.close(wire.CLOSE_TIMEOUT, "hello timeout")
                return
            try:
                hello = wire.parse_hello(self._decode_extension_frame(raw))
            except wire.UnsupportedProtocolError:
                # An extension from before protocol 2 (the owner has not reloaded it yet). Its
                # hello cannot carry this session's token, so it is refused without burning.
                await connection.close(wire.CLOSE_PROTOCOL_ERROR, "unsupported protocol version")
                return
            except wire.ProtocolViolationError as exc:
                await connection.close(wire.CLOSE_PROTOCOL_ERROR, f"invalid hello: {exc}"[:120])
                return
            session_ok = hmac.compare_digest(self._session_key.encode("utf-8"), hello.session_key.encode("utf-8"))
            if not (self._token_equals(self._pairing_token, hello.token) and session_ok):
                self._failed_auth_attempts += 1
                logger.warning(
                    "[UserChromeRelay] rejected extension hello with an invalid session token (%s/%s)",
                    self._failed_auth_attempts,
                    self.config.max_failed_auth_attempts,
                )
                await connection.close(wire.CLOSE_UNAUTHORIZED, "invalid session token")
                if self._failed_auth_attempts >= self.config.max_failed_auth_attempts:
                    self._end_pairing("too many invalid session attempts", code=wire.END_REASON_AUTH_FAILED)
                    self._spawn_background(self._shutdown_transport(), name="user-chrome-relay-burn")
                return
            authenticated = True
            self._pairing_token = None
            origin = (connection.request.headers.get("Origin") if connection.request else None) or ""
            self._extension_id = origin.removeprefix("chrome-extension://") or None
            # Keep the handshake data, not the (consumed) token.
            self._extension_hello = dataclasses.replace(hello, token="")
            self._extension_policy = dict(hello.policy)
            self._extension_outbox = _Outbox(
                connection,
                label="extension",
                max_messages=self.config.max_outbound_queue_messages,
                max_bytes=self.config.max_outbound_queue_bytes,
                on_overflow=lambda: self._end_pairing(
                    "relay-to-extension queue overflow", code=wire.END_REASON_QUEUE_OVERFLOW
                ),
            )
            self._extension_outbox.send(
                {
                    "type": "hello_ok",
                    "protocol": wire.PROTOCOL_VERSION,
                    "sessionKey": self._session_key,
                    "clientName": self.config.client_name,
                }
            )
            self._state = STATE_CONNECTED
            self._extension_last_seen = asyncio.get_running_loop().time()
            logger.info("[UserChromeRelay] extension joined the session (version %s)", hello.extension_version or "unknown")
            async for raw in connection:
                self._extension_last_seen = asyncio.get_running_loop().time()
                if self._state == STATE_CLOSED:
                    break
                try:
                    self._on_extension_frame(self._decode_extension_frame(raw))
                except wire.ProtocolViolationError as exc:
                    self._end_pairing(f"browser extension protocol violation: {exc}", code=wire.END_REASON_PROTOCOL_ERROR)
                    break
            if self._state != STATE_CLOSED:
                self._end_pairing("the browser extension disconnected", code=wire.END_REASON_EXTENSION_DISCONNECTED)
        except ConnectionClosed:
            if authenticated and self._state != STATE_CLOSED:
                self._end_pairing(
                    "the browser extension connection was lost", code=wire.END_REASON_EXTENSION_DISCONNECTED
                )
        except Exception:
            logger.exception("[UserChromeRelay] internal error while handling the extension connection")
            if authenticated:
                self._end_pairing(
                    "internal relay error while handling the browser extension", code=wire.END_REASON_INTERNAL_ERROR
                )
            raise
        finally:
            if not authenticated and self._extension_conn is connection:
                self._extension_conn = None
            if authenticated:
                if self._extension_outbox is not None:
                    await self._extension_outbox.wait_closed(timeout=5.0)
                if self._state == STATE_CLOSED:
                    self._spawn_background(self._shutdown_transport(), name="user-chrome-relay-shutdown")

    @staticmethod
    def _decode_extension_frame(raw: str | bytes) -> dict[str, Any]:
        if not isinstance(raw, str):
            raise wire.ProtocolViolationError("frames must be text")
        try:
            message = json.loads(raw)
        except ValueError as exc:
            raise wire.ProtocolViolationError("frame is not valid JSON") from exc
        if not isinstance(message, dict):
            raise wire.ProtocolViolationError("frame must be a JSON object")
        message_type = message.get("type")
        if message_type not in wire.EXTENSION_MESSAGE_TYPES:
            raise wire.ProtocolViolationError("unknown frame type")
        return message

    def _on_extension_frame(self, message: dict[str, Any]) -> None:
        message_type = message["type"]
        if message_type == "response":
            self._on_extension_response(message)
        elif message_type == "cdp_event":
            self._on_cdp_event(message)
        elif message_type == "tab_shared":
            self._on_tab_shared(wire.parse_tab_descriptor(message.get("tab")))
        elif message_type == "tab_updated":
            self._on_tab_updated(message)
        elif message_type == "tab_unshared":
            self._on_tab_unshared(message)
        elif message_type == "debugger_detached":
            self._on_debugger_detached(message)
        elif message_type == "ready":
            if self._state == STATE_CONNECTED:
                self._state = STATE_READY
                if self._expiry_handle is not None:
                    self._expiry_handle.cancel()
                self._ready_or_closed.set()
                logger.info("[UserChromeRelay] extension ready with %s shared tab(s)", len(self._model.tabs()))
        elif message_type == "policy_changed":
            self._extension_policy = wire.parse_policy(message.get("policy"))
        elif message_type == "ping":
            if self._extension_outbox is not None:
                self._extension_outbox.send({"type": "pong", "t": message.get("t")})
        elif message_type == "bye":
            code = wire.bye_end_reason(message.get("reason"))
            self._end_pairing(f"the session ended in the owner's browser ({code})", code=code)
        elif message_type == "hello":
            raise wire.ProtocolViolationError("duplicate hello")

    # ---------------------------------------------------- extension requests
    def _ext_request(
        self,
        op: str,
        payload: dict[str, Any],
        *,
        timeout: float,
        on_done: Callable[[dict[str, Any] | None, CdpError | None], None],
        client_generation: int | None = None,
    ) -> None:
        outbox = self._extension_outbox
        if self._state not in (STATE_CONNECTED, STATE_READY) or outbox is None or not outbox.accepting:
            raise CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay: the browser extension is not connected")
        if len(self._pending) >= self.config.max_pending_requests:
            raise CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay is busy: too many in-flight commands")
        self._next_request_id += 1
        request_id = self._next_request_id
        timer = asyncio.get_running_loop().call_later(timeout, self._on_request_timeout, request_id, timeout)
        tab_id = payload.get("tabId")
        self._pending[request_id] = _Pending(
            op=op,
            on_done=on_done,
            timer=timer,
            tab_id=tab_id if isinstance(tab_id, int) else None,
            client_generation=client_generation,
        )
        if not outbox.send({"type": "request", "id": request_id, "op": op, **payload}):
            self._fail_pending(
                request_id, CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay: could not reach the extension")
            )

    def _ext_call(self, op: str, payload: dict[str, Any], *, timeout: float) -> asyncio.Future[dict[str, Any]]:
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result or {})

        self._ext_request(op, payload, timeout=timeout, on_done=_done)
        return future

    def _on_request_timeout(self, request_id: int, timeout: float) -> None:
        pending = self._pending.get(request_id)
        if pending is None:
            return
        self._diagnostic(f"extension did not answer '{pending.op}' within {timeout:.0f}s")
        self._fail_pending(
            request_id,
            CdpError(
                CDP_SERVER_ERROR,
                f"KAIT user Chrome relay: the browser extension did not answer within {timeout:.0f}s",
            ),
        )
        if pending.op == "attach" and pending.tab_id is not None:
            self._compensating_detach(pending.tab_id)

    def _compensating_detach(self, tab_id: int) -> None:
        """Release a debugger whose attach outlived its timeout (the extension may still finish it)."""
        if self._state not in (STATE_CONNECTED, STATE_READY) or self._model.tab(tab_id) is None:
            return

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            if error is not None:
                self._diagnostic(f"compensating detach for tab {tab_id} failed", error.message)

        try:
            self._ext_request("detach", {"tabId": tab_id}, timeout=self.config.tab_operation_timeout_s, on_done=_done)
        except CdpError as error:
            self._diagnostic(f"compensating detach for tab {tab_id} could not be sent", error.message)

    def _fail_pending(self, request_id: int, error: CdpError) -> None:
        pending = self._pending.pop(request_id, None)
        if pending is None:
            return
        pending.timer.cancel()
        pending.on_done(None, error)

    def _on_extension_response(self, message: dict[str, Any]) -> None:
        request_id = wire.require_int(message, "id", minimum=1)
        error = wire.parse_response_error(message.get("error")) if "error" in message else None
        pending = self._pending.pop(request_id, None)
        if pending is None:
            logger.debug("[UserChromeRelay] dropped late extension response")
            return
        pending.timer.cancel()
        if error is not None:
            code, text = error
            pending.on_done(None, CdpError(code, text))
            return
        result = message.get("result", {})
        if not isinstance(result, dict):
            pending.on_done(None, CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay: malformed extension result"))
            return
        pending.on_done(result, None)

    # ------------------------------------------------------ extension events
    def _tab_lock(self, tab_id: int) -> asyncio.Lock:
        lock = self._tab_locks.get(tab_id)
        if lock is None:
            lock = asyncio.Lock()
            self._tab_locks[tab_id] = lock
        return lock

    def _on_cdp_event(self, message: dict[str, Any]) -> None:
        tab_id = wire.require_int(message, "tabId", minimum=0)
        child_session = wire.optional_session_id(message)
        method = wire.require_text(message, "method", max_chars=_MAX_METHOD_CHARS, allow_empty=False)
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise wire.ProtocolViolationError("'params' must be an object")
        tab = self._model.tab(tab_id)
        if tab is None:
            return
        if method in ("Target.attachedToTarget", "Target.detachedFromTarget"):
            nested = params.get("sessionId")
            if isinstance(nested, str):
                if method == "Target.attachedToTarget":
                    info = params.get("targetInfo")
                    target_id = info.get("targetId") if isinstance(info, dict) else None
                    tab.child_sessions[nested] = target_id if isinstance(target_id, str) else ""
                else:
                    tab.child_sessions.pop(nested, None)
        params = self.config.method_policy.scrub_event(method, params)
        if child_session is not None:
            if child_session not in tab.child_sessions:
                logger.debug("[UserChromeRelay] dropped event for an unknown child session")
                return
            self._emit(method, params, session_id=child_session)
            return
        for recipient in self._model.event_recipients(tab, method):
            self._emit(method, params, session_id=recipient)

    def _on_tab_shared(self, descriptor: wire.TabDescriptor) -> None:
        if self._model.tab(descriptor.tab_id) is not None:
            return
        try:
            tab = self._model.add_tab(descriptor)
        except ValueError as exc:
            raise wire.ProtocolViolationError(str(exc)) from exc
        logger.info("[UserChromeRelay] tab %s shared (%s)", tab.tab_id, tab.origin)
        if self._client_outbox is None:
            return
        if self._model.discover and matches_target_filter(self._model.discover_filter, "page"):
            self._emit("Target.targetCreated", {"targetInfo": self._model.target_info(tab)})
        if self._model.auto_attach and matches_target_filter(self._model.auto_attach_filter, "page"):
            self._spawn_client_task(self._auto_attach_tab(self._client_generation, tab), name="auto-attach")

    def _on_tab_updated(self, message: dict[str, Any]) -> None:
        tab_id = wire.require_int(message, "tabId", minimum=0)
        url = wire.page_text(message, "url", max_chars=wire.MAX_URL_CHARS)
        title = wire.page_text(message, "title", max_chars=wire.MAX_TITLE_CHARS)
        tab = self._model.tab(tab_id)
        if tab is None:
            return
        if tab.url == url and tab.title == title:
            return
        tab.url = url
        tab.title = title
        if self._client_outbox is None:
            return
        if self._model.discover:
            self._emit("Target.targetInfoChanged", {"targetInfo": self._model.target_info(tab)})
        if tab.wants_reattach and not tab.attached and self._model.auto_attach:
            self._spawn_client_task(self._auto_attach_tab(self._client_generation, tab), name="reattach")

    def _on_tab_unshared(self, message: dict[str, Any]) -> None:
        tab_id = wire.require_int(message, "tabId", minimum=0)
        removed = self._model.remove_tab(tab_id)
        lock = self._tab_locks.get(tab_id)
        if lock is not None and not lock.locked():
            del self._tab_locks[tab_id]
        if removed is None:
            return
        tab, notice = removed
        logger.info("[UserChromeRelay] tab %s unshared", tab_id)
        self._emit_detach_notice(notice)
        if self._model.discover:
            self._emit("Target.targetDestroyed", {"targetId": tab.target_id})

    def _on_debugger_detached(self, message: dict[str, Any]) -> None:
        tab_id = wire.require_int(message, "tabId", minimum=0)
        tab = self._model.tab(tab_id)
        if tab is None:
            return
        had_sessions = bool(tab.sessions)
        tab.attached = False
        notice = self._model.drop_tab_sessions(tab)
        self._emit_detach_notice(notice)
        if had_sessions:
            self._diagnostic(f"chrome.debugger detached from shared tab {tab_id}; client sessions were closed")
        if self._client_outbox is not None and self._model.auto_attach:
            tab.wants_reattach = True
            self._spawn_client_task(
                self._auto_attach_tab(self._client_generation, tab, delay=_REATTACH_DELAY_S), name="reattach"
            )

    def _emit_detach_notice(self, notice: DetachNotice) -> None:
        for recipient, child_session, child_target in notice.child_detaches:
            self._emit(
                "Target.detachedFromTarget",
                {"sessionId": child_session, "targetId": child_target},
                session_id=recipient,
            )
        for session_id, target_id in notice.session_detaches:
            self._emit("Target.detachedFromTarget", {"sessionId": session_id, "targetId": target_id})

    # =========================================================== CDP client
    async def _serve_client(self, connection: ServerConnection) -> None:
        if self._state != STATE_READY:
            await connection.close(1013, "browser extension not ready")
            return
        if self._client_conn is not None:
            await connection.close(wire.CLOSE_CONFLICT, "another CDP client is already connected")
            return
        self._client_conn = connection
        self._client_generation += 1
        generation = self._client_generation
        self._client_inflight = 0
        outbox = _Outbox(
            connection,
            label="cdp-client",
            max_messages=self.config.max_outbound_queue_messages,
            max_bytes=self.config.max_outbound_queue_bytes,
            on_overflow=lambda: self._diagnostic("CDP client did not keep up; relay-to-client queue overflowed"),
        )
        self._client_outbox = outbox
        logger.info("[UserChromeRelay] CDP client connected")
        try:
            async for raw in connection:
                if not outbox.accepting:
                    break
                self._on_client_frame(generation, raw)
        except ConnectionClosed:
            logger.debug("[UserChromeRelay] CDP client connection closed")
        except Exception:
            logger.exception("[UserChromeRelay] internal error while handling the CDP client; disconnecting it")
            raise
        finally:
            self._on_client_closed(generation)
            outbox.close_after_flush(wire.CLOSE_NORMAL, "client disconnected")
            await outbox.wait_closed(timeout=5.0)

    def _on_client_closed(self, generation: int) -> None:
        if generation != self._client_generation or self._client_conn is None:
            return
        logger.info("[UserChromeRelay] CDP client disconnected")
        self._client_conn = None
        self._client_outbox = None
        self._client_generation += 1
        for task in list(self._client_tasks):
            task.cancel()
        # Nobody can receive answers to the old client's commands; free their
        # slots so a reconnecting client is not refused as busy. Late extension
        # responses for them are dropped.
        gone = CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay: the CDP client disconnected")
        for request_id, pending in list(self._pending.items()):
            if pending.client_generation == generation:
                self._fail_pending(request_id, gone)
        if self._state == STATE_CLOSED:
            return
        for tab in self._model.reset_client_state():
            self._spawn_background(self._detach_tab_if_unused(tab), name="user-chrome-relay-detach")

    def _spawn_client_task(self, coro: Awaitable[Any], *, name: str) -> None:
        task = asyncio.get_running_loop().create_task(coro, name=f"user-chrome-relay-{name}")  # type: ignore[arg-type]
        self._client_tasks.add(task)
        task.add_done_callback(self._client_tasks.discard)

    def _emit(self, method: str, params: dict[str, Any], *, session_id: str | None = None) -> None:
        outbox = self._client_outbox
        if outbox is None:
            return
        message: dict[str, Any] = {"method": method, "params": params}
        if session_id is not None:
            message["sessionId"] = session_id
        outbox.send(message)

    def _respond(
        self,
        generation: int,
        message_id: int,
        session_id: str | None,
        *,
        result: dict[str, Any] | None = None,
        error: CdpError | None = None,
    ) -> None:
        if generation != self._client_generation:
            return
        self._client_inflight = max(0, self._client_inflight - 1)
        outbox = self._client_outbox
        if outbox is None:
            return
        payload: dict[str, Any] = {"id": message_id}
        if error is not None:
            payload["error"] = error.to_wire()
        else:
            payload["result"] = result if result is not None else {}
        if session_id is not None:
            payload["sessionId"] = session_id
        outbox.send(payload)

    def _on_client_frame(self, generation: int, raw: str | bytes) -> None:
        outbox = self._client_outbox
        if outbox is None:
            return
        if not isinstance(raw, str):
            outbox.send({"error": {"code": CDP_PARSE_ERROR, "message": "Message must be a valid JSON"}})
            return
        try:
            message = json.loads(raw)
        except ValueError:
            outbox.send({"error": {"code": CDP_PARSE_ERROR, "message": "Message must be a valid JSON"}})
            return
        if not isinstance(message, dict):
            outbox.send({"error": {"code": CDP_PARSE_ERROR, "message": "Message must be an object"}})
            return
        message_id = message.get("id")
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            outbox.send({"error": {"code": CDP_INVALID_REQUEST, "message": "Message must have integer 'id' property"}})
            return
        raw_session = message.get("sessionId")
        session_id = raw_session if isinstance(raw_session, str) else None
        self._client_inflight += 1
        method = message.get("method")
        if not isinstance(method, str) or not method or len(method) > _MAX_METHOD_CHARS:
            self._respond(
                generation,
                message_id,
                session_id,
                error=CdpError(CDP_INVALID_REQUEST, "Message must have string 'method' property"),
            )
            return
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._respond(generation, message_id, session_id, error=CdpError(CDP_INVALID_PARAMS, "Invalid parameters"))
            return
        if raw_session is not None and session_id is None:
            self._respond(
                generation, message_id, None, error=CdpError(CDP_INVALID_REQUEST, "sessionId must be a string")
            )
            return
        if self._client_inflight > self.config.max_pending_requests:
            self._respond(
                generation,
                message_id,
                session_id,
                error=CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay is busy: too many in-flight commands"),
            )
            return
        try:
            if session_id is None:
                self._on_root_command(generation, message_id, method, params)
            else:
                self._on_session_command(generation, message_id, session_id, method, params)
        except CdpError as error:
            self._respond(generation, message_id, session_id, error=error)

    # ------------------------------------------------------ root (browser)
    def _run_emulated(
        self,
        generation: int,
        message_id: int,
        coro: Awaitable[dict[str, Any]],
        *,
        name: str,
    ) -> None:
        async def _runner() -> None:
            try:
                result = await coro
            except CdpError as error:
                self._respond(generation, message_id, None, error=error)
            except _StaleClientError:
                logger.debug("[UserChromeRelay] dropped result of %s for a disconnected client", name)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[UserChromeRelay] internal error while emulating %s", name)
                self._respond(
                    generation,
                    message_id,
                    None,
                    error=CdpError(CDP_SERVER_ERROR, f"KAIT user Chrome relay internal error in {name}"),
                )
            else:
                self._respond(generation, message_id, None, result=result)

        self._spawn_client_task(_runner(), name=name)

    def _check_generation(self, generation: int) -> None:
        if generation != self._client_generation or self._state == STATE_CLOSED:
            raise _StaleClientError()

    def _on_root_command(self, generation: int, message_id: int, method: str, params: dict[str, Any]) -> None:
        refusal = self.config.method_policy.check(method, params, session_level=False)
        if refusal is not None:
            raise refusal
        model = self._model
        if method == "Browser.getVersion":
            hello = self._extension_hello
            assert hello is not None
            self._respond(
                generation,
                message_id,
                None,
                result={
                    "protocolVersion": _PROTOCOL_VERSION_STRING,
                    "product": hello.product,
                    "revision": "",
                    "userAgent": hello.user_agent,
                    "jsVersion": "",
                },
            )
        elif method == "Target.setDiscoverTargets":
            discover = params.get("discover")
            if not isinstance(discover, bool):
                raise CdpError(CDP_INVALID_PARAMS, "Invalid parameters: discover: boolean value expected")
            was_enabled = model.discover
            model.discover = discover
            model.discover_filter = params.get("filter")
            if discover and not was_enabled:
                for tab in model.tabs():
                    if matches_target_filter(model.discover_filter, "page"):
                        self._emit("Target.targetCreated", {"targetInfo": model.target_info(tab)})
            self._respond(generation, message_id, None, result={})
        elif method == "Target.getTargets":
            target_filter = params.get("filter", model.discover_filter if model.discover else None)
            infos = [model.target_info(tab) for tab in model.tabs() if matches_target_filter(target_filter, "page")]
            self._respond(generation, message_id, None, result={"targetInfos": infos})
        elif method == "Target.getTargetInfo":
            target_id = params.get("targetId")
            if target_id is None:
                info = model.browser_target_info()
            else:
                tab = model.tab_by_target(target_id)
                if tab is None:
                    raise CdpError(CDP_INVALID_PARAMS, "No target with given id found")
                info = model.target_info(tab)
            self._respond(generation, message_id, None, result={"targetInfo": info})
        elif method == "Target.getBrowserContexts":
            # Only the user's default profile context is reachable; CDP lists
            # non-default contexts only, so the truthful answer is empty.
            self._respond(generation, message_id, None, result={"browserContextIds": []})
        elif method == "Target.setAutoAttach":
            self._run_emulated(generation, message_id, self._cmd_set_auto_attach(generation, params), name=method)
        elif method == "Target.attachToTarget":
            self._run_emulated(generation, message_id, self._cmd_attach_to_target(generation, params), name=method)
        elif method == "Target.detachFromTarget":
            self._cmd_detach_from_target(generation, message_id, params)
        elif method == "Target.createTarget":
            self._run_emulated(generation, message_id, self._cmd_create_target(generation, params), name=method)
        elif method == "Target.closeTarget":
            self._run_emulated(generation, message_id, self._cmd_tab_op(generation, "close_tab", params), name=method)
        elif method == "Target.activateTarget":
            self._run_emulated(
                generation, message_id, self._cmd_tab_op(generation, "activate_tab", params), name=method
            )
        elif method.startswith("Target."):
            raise CdpError.unsupported(method, "only the user's shared tabs in the default profile are exposed")
        elif method.startswith("Browser."):
            raise CdpError.unsupported(method, "chrome.debugger cannot access the Browser domain of the user's Chrome")
        elif method.startswith("Storage.") and method in {"Storage.getCookies", "Storage.setCookies"}:
            # Reached only when the operator policy allows cookie access.
            self._forward_browser_level(generation, message_id, method, params)
        else:
            raise CdpError(CDP_METHOD_NOT_FOUND, f"'{method}' wasn't found")

    def _forward_browser_level(self, generation: int, message_id: int, method: str, params: dict[str, Any]) -> None:
        tab = next((candidate for candidate in self._model.tabs() if candidate.attached), None)
        if tab is None:
            raise CdpError(
                CDP_SERVER_ERROR,
                f"KAIT user Chrome relay: {method} needs at least one attached shared tab to run through",
            )

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            self._respond(generation, message_id, None, result=result, error=error)

        self._ext_request(
            "cdp",
            {"tabId": tab.tab_id, "sessionId": None, "method": method, "params": params},
            timeout=self.config.command_timeout_s,
            on_done=_done,
            client_generation=generation,
        )

    async def _cmd_set_auto_attach(self, generation: int, params: dict[str, Any]) -> dict[str, Any]:
        auto_attach = params.get("autoAttach")
        if not isinstance(auto_attach, bool):
            raise CdpError(CDP_INVALID_PARAMS, "Invalid parameters: autoAttach: boolean value expected")
        if auto_attach and params.get("flatten") is not True:
            raise CdpError(CDP_INVALID_PARAMS, "Only flatten protocol is supported by the KAIT user Chrome relay")
        model = self._model
        model.auto_attach = auto_attach
        model.auto_attach_filter = params.get("filter")
        if not auto_attach:
            return {}
        if not matches_target_filter(model.auto_attach_filter, "page"):
            return {}
        for tab in model.tabs():
            # Tabs this client already attached explicitly keep their session;
            # the relay does not create duplicate sessions for them.
            if tab.sessions:
                continue
            try:
                await self._attach_session(generation, tab)
            except CdpError as error:
                self._diagnostic(f"auto-attach to shared tab {tab.tab_id} failed", error.message)
        return {}

    async def _auto_attach_tab(self, generation: int, tab: SharedTab, *, delay: float = 0.0) -> None:
        if delay:
            await asyncio.sleep(delay)
        try:
            self._check_generation(generation)
            if self._model.tab(tab.tab_id) is not tab or tab.sessions:
                return
            if not self._model.auto_attach or not matches_target_filter(self._model.auto_attach_filter, "page"):
                return
            await self._attach_session(generation, tab)
            tab.wants_reattach = False
        except CdpError as error:
            self._diagnostic(f"attaching shared tab {tab.tab_id} failed", error.message)
        except _StaleClientError:
            logger.debug("[UserChromeRelay] skipped auto-attach for a disconnected client")

    async def _cmd_attach_to_target(self, generation: int, params: dict[str, Any]) -> dict[str, Any]:
        target_id = params.get("targetId")
        if not isinstance(target_id, str):
            raise CdpError(CDP_INVALID_PARAMS, "Invalid parameters: targetId: string value expected")
        if params.get("flatten") is not True:
            raise CdpError(CDP_INVALID_PARAMS, "Only flatten sessions are supported by the KAIT user Chrome relay")
        tab = self._model.tab_by_target(target_id)
        if tab is None:
            raise CdpError(CDP_INVALID_PARAMS, "No target with given id found")
        session_id = await self._attach_session(generation, tab)
        return {"sessionId": session_id}

    async def _attach_session(self, generation: int, tab: SharedTab) -> str:
        await self._ensure_tab_attached(generation, tab)
        self._check_generation(generation)
        if self._model.tab(tab.tab_id) is not tab or not tab.attached:
            raise CdpError(CDP_SERVER_ERROR, "the tab stopped being shared while attaching")
        session = self._model.create_session(tab)
        self._emit(
            "Target.attachedToTarget",
            {
                "sessionId": session.session_id,
                "targetInfo": self._model.target_info(tab),
                "waitingForDebugger": False,
            },
        )
        if self._model.discover and len(tab.sessions) == 1:
            self._emit("Target.targetInfoChanged", {"targetInfo": self._model.target_info(tab)})
        return session.session_id

    async def _ensure_tab_attached(self, generation: int, tab: SharedTab) -> None:
        async with self._tab_lock(tab.tab_id):
            self._check_generation(generation)
            if self._model.tab(tab.tab_id) is not tab:
                raise CdpError(CDP_SERVER_ERROR, "the tab is no longer shared")
            if tab.attached:
                return
            future = self._ext_call("attach", {"tabId": tab.tab_id}, timeout=self.config.tab_operation_timeout_s)
            # The attachment state must follow the extension even if this
            # awaiting task is cancelled (client disconnect).
            future.add_done_callback(lambda done: self._on_attach_done(tab, done))
            await asyncio.shield(future)

    def _on_attach_done(self, tab: SharedTab, future: asyncio.Future[dict[str, Any]]) -> None:
        if future.cancelled() or future.exception() is not None:
            return
        if self._model.tab(tab.tab_id) is not tab:
            return
        result = future.result()
        target_id = result.get("targetId")
        url = result.get("url")
        title = result.get("title")
        if isinstance(target_id, str) and target_id and target_id != tab.target_id:
            if self._model.tab_by_target(target_id) is None:
                if self._model.discover:
                    self._emit("Target.targetDestroyed", {"targetId": tab.target_id})
                tab.target_id = target_id
                if self._model.discover:
                    self._emit("Target.targetCreated", {"targetInfo": self._model.target_info(tab)})
            else:
                self._diagnostic(f"extension reported a duplicate target id for tab {tab.tab_id}")
        if isinstance(url, str) and len(url) <= wire.MAX_URL_CHARS:
            tab.url = url
        if isinstance(title, str) and len(title) <= wire.MAX_TITLE_CHARS:
            tab.title = title
        tab.attached = True
        tab.wants_reattach = False
        if self._client_outbox is None and self._state != STATE_CLOSED:
            # The client that asked for this attachment is gone; do not leave
            # the user's tab under an idle debugger.
            self._spawn_background(self._detach_tab_if_unused(tab), name="user-chrome-relay-detach")

    async def _detach_tab_if_unused(self, tab: SharedTab) -> None:
        async with self._tab_lock(tab.tab_id):
            if self._model.tab(tab.tab_id) is not tab or tab.sessions or not tab.attached:
                return
            if self._state not in (STATE_CONNECTED, STATE_READY):
                return
            try:
                await self._ext_call("detach", {"tabId": tab.tab_id}, timeout=self.config.tab_operation_timeout_s)
            except CdpError as error:
                # State unknown (e.g. the answer is late). Treat the tab as
                # detached: the next attach is idempotent in the extension, so
                # both sides converge instead of the relay routing to a tab the
                # extension already released.
                self._diagnostic(f"detaching chrome.debugger from tab {tab.tab_id} failed", error.message)
            if self._model.tab(tab.tab_id) is tab and not tab.sessions:
                tab.attached = False

    def _internal_tab_command(self, tab: SharedTab, method: str, params: dict[str, Any]) -> None:
        """Relay-originated cleanup command on a tab's root session; failures become diagnostics."""

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            if error is not None:
                self._diagnostic(f"cleanup command {method} on tab {tab.tab_id} failed", error.message)

        try:
            self._ext_request(
                "cdp",
                {"tabId": tab.tab_id, "sessionId": None, "method": method, "params": params},
                timeout=self.config.command_timeout_s,
                on_done=_done,
            )
        except CdpError as error:
            self._diagnostic(f"cleanup command {method} on tab {tab.tab_id} could not be sent", error.message)

    def _cmd_detach_from_target(self, generation: int, message_id: int, params: dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        if not isinstance(session_id, str):
            raise CdpError(
                CDP_INVALID_PARAMS,
                "Invalid parameters: sessionId is required (targetId-based detach is not supported)",
            )
        alias = self._model.session(session_id)
        if alias is not None:
            # State this session switched on in Chrome that no remaining alias
            # session uses must be switched off, or e.g. Fetch interception
            # would keep pausing the user's requests with nobody answering.
            orphan_domains = sorted(
                domain for domain in alias.enabled_domains if not self._model.other_session_has_domain(alias, domain)
            )
            orphan_auto_attach = alias.auto_attach and not self._model.other_session_auto_attaches(alias)
            removed = self._model.remove_session(session_id)
            assert removed is not None
            tab, notice = removed
            self._emit_detach_notice(notice)
            if self._model.discover and not tab.sessions:
                self._emit("Target.targetInfoChanged", {"targetInfo": self._model.target_info(tab)})
            self._respond(generation, message_id, None, result={})
            if not tab.sessions:
                # Detaching the debugger resets every domain at once.
                self._spawn_background(self._detach_tab_if_unused(tab), name="user-chrome-relay-detach")
            else:
                for domain in orphan_domains:
                    self._internal_tab_command(tab, f"{domain}.disable", {})
                if orphan_auto_attach:
                    self._internal_tab_command(
                        tab,
                        "Target.setAutoAttach",
                        {"autoAttach": False, "waitForDebuggerOnStart": False, "flatten": True},
                    )
            return
        owner = self._model.owner_of_child(session_id)
        if owner is None:
            raise CdpError(CDP_INVALID_PARAMS, "No session with given id")

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            self._respond(generation, message_id, None, result=result, error=error)

        self._ext_request(
            "cdp",
            {"tabId": owner.tab_id, "sessionId": None, "method": "Target.detachFromTarget", "params": params},
            timeout=self.config.command_timeout_s,
            on_done=_done,
            client_generation=generation,
        )

    async def _cmd_create_target(self, generation: int, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("browserContextId") not in (None, ""):
            raise CdpError.unsupported("Target.createTarget", "browserContextId is not available")
        url = params.get("url") or "about:blank"
        future = self._ext_call(
            "create_tab",
            {
                "url": url,
                "background": bool(params.get("background", False)),
                "newWindow": bool(params.get("newWindow", False)),
            },
            timeout=self.config.tab_operation_timeout_s,
        )
        # The extension shares the new tab as soon as it exists, so register it
        # even if this command's client disconnects before the answer arrives.
        future.add_done_callback(self._on_create_tab_done)
        result = await asyncio.shield(future)
        self._check_generation(generation)
        tab_payload = result.get("tab")
        tab_id = tab_payload.get("tabId") if isinstance(tab_payload, dict) else None
        tab = self._model.tab(tab_id) if isinstance(tab_id, int) else None
        if tab is None:
            raise CdpError(CDP_SERVER_ERROR, "KAIT user Chrome relay: the extension returned an invalid tab")
        if (
            self._model.auto_attach
            and matches_target_filter(self._model.auto_attach_filter, "page")
            and not tab.sessions
        ):
            await self._attach_session(generation, tab)
        return {"targetId": tab.target_id}

    def _on_create_tab_done(self, future: asyncio.Future[dict[str, Any]]) -> None:
        if future.cancelled() or future.exception() is not None or self._state == STATE_CLOSED:
            return
        try:
            descriptor = wire.parse_tab_descriptor(future.result().get("tab"))
        except wire.ProtocolViolationError as exc:
            self._diagnostic("extension returned an invalid tab for Target.createTarget", str(exc))
            return
        if self._model.tab(descriptor.tab_id) is not None:
            return
        try:
            tab = self._model.add_tab(descriptor)
        except ValueError as exc:
            self._diagnostic("extension returned a conflicting tab for Target.createTarget", str(exc))
            return
        if (
            self._client_outbox is not None
            and self._model.discover
            and matches_target_filter(self._model.discover_filter, "page")
        ):
            self._emit("Target.targetCreated", {"targetInfo": self._model.target_info(tab)})

    async def _cmd_tab_op(self, generation: int, op: str, params: dict[str, Any]) -> dict[str, Any]:
        tab = self._model.tab_by_target(params.get("targetId"))
        if tab is None:
            raise CdpError(CDP_INVALID_PARAMS, "No target with given id found")
        await self._ext_call(op, {"tabId": tab.tab_id}, timeout=self.config.tab_operation_timeout_s)
        self._check_generation(generation)
        return {"success": True} if op == "close_tab" else {}

    # --------------------------------------------------------------- sessions
    def _on_session_command(
        self,
        generation: int,
        message_id: int,
        session_id: str,
        method: str,
        params: dict[str, Any],
    ) -> None:
        model = self._model
        alias = model.session(session_id)
        if alias is not None:
            tab = model.tab(alias.tab_id)
            child_session: str | None = None
        else:
            tab = model.owner_of_child(session_id)
            child_session = session_id if tab is not None else None
        if tab is None:
            raise CdpError(CDP_SESSION_NOT_FOUND, "Session with given id not found.")
        refusal = self.config.method_policy.check(method, params, session_level=True)
        if refusal is None:
            refusal = tab_method_refusal(method, kait_group_id=tab.group_id)
        if refusal is not None:
            raise refusal
        if method == "Target.detachFromTarget":
            nested = params.get("sessionId")
            if not isinstance(nested, str) or nested not in tab.child_sessions:
                raise CdpError(CDP_INVALID_PARAMS, "No session with given id")
        elif method == "Target.getTargetInfo":
            requested = params.get("targetId")
            if requested is not None and requested != tab.target_id and requested not in tab.child_sessions.values():
                raise CdpError.policy_denied(method, "only this tab and its child targets are visible on a tab session")

        toggle = model.domain_toggle(method)
        if alias is not None:
            if toggle is not None and not toggle[1] and model.other_session_has_domain(alias, toggle[0]):
                # Another client session on this tab still needs the domain;
                # stop delivering its events to this session only.
                alias.enabled_domains.discard(toggle[0])
                self._respond(generation, message_id, session_id, result={})
                return
            if method == "Target.setAutoAttach" and params.get("autoAttach") is False:
                if model.other_session_auto_attaches(alias):
                    alias.auto_attach = False
                    self._respond(generation, message_id, session_id, result={})
                    return

        def _done(result: dict[str, Any] | None, error: CdpError | None) -> None:
            if error is None and alias is not None and model.session(alias.session_id) is alias:
                if toggle is not None:
                    if toggle[1]:
                        alias.enabled_domains.add(toggle[0])
                    else:
                        alias.enabled_domains.discard(toggle[0])
                elif method == "Target.setAutoAttach":
                    alias.auto_attach = bool(params.get("autoAttach"))
            self._respond(generation, message_id, session_id, result=result, error=error)

        self._ext_request(
            "cdp",
            {"tabId": tab.tab_id, "sessionId": child_session, "method": method, "params": params},
            timeout=self.config.command_timeout_s,
            on_done=_done,
            client_generation=generation,
        )


class RelayHandle:
    """Owner-facing handle of one relay session.

    ``cdp_http_url`` (path transport) embeds a secret. Do not log it or persist it in
    user-visible state.
    """

    def __init__(self, relay: UserChromeRelay) -> None:
        self._relay = relay

    @property
    def port(self) -> int:
        return self._relay.port

    @property
    def session_key(self) -> str:
        return self._relay.session_key

    @property
    def state(self) -> str:
        return self._relay.state

    @property
    def closed_reason(self) -> str | None:
        return self._relay.closed_reason

    @property
    def end_reason_code(self) -> str | None:
        return self._relay.end_reason_code

    @property
    def cdp_http_url(self) -> str:
        return self._relay.cdp_http_url

    @property
    def cdp_headers(self) -> dict[str, str]:
        return self._relay.cdp_headers

    @property
    def extension_ws_url(self) -> str:
        return self._relay.extension_ws_url

    def extension_offer(self, extension_id: str) -> ExtensionOffer:
        return self._relay.extension_offer(extension_id)

    async def wait_for_extension(self, timeout: float) -> ExtensionInfo:
        return await self._relay.wait_for_extension(timeout)

    def extension_info(self) -> ExtensionInfo | None:
        return self._relay.extension_info()

    def shared_tabs(self) -> list[SharedTabSnapshot]:
        return self._relay.shared_tabs()

    def diagnostics(self) -> list[str]:
        return self._relay.diagnostics()

    def security_warnings(self) -> list[str]:
        return self._relay.security_warnings()

    async def wait_closed(self) -> None:
        await self._relay.wait_closed()

    async def close(self, reason: str = "closed by KAIT", *, code: str = wire.END_REASON_CLOSED_BY_KAIT) -> None:
        await self._relay.close(reason, code=code)

    async def __aenter__(self) -> "RelayHandle":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    def __repr__(self) -> str:
        port = self._relay._port
        return f"RelayHandle(port={port}, state={self.state!r}, end_reason_code={self.end_reason_code!r})"


async def start_user_chrome_relay(config: RelayConfig | None = None) -> RelayHandle:
    """Start a relay session on an ephemeral loopback port (the connector hub offers it)."""
    relay = UserChromeRelay(config or RelayConfig())
    await relay.start()
    return RelayHandle(relay)
