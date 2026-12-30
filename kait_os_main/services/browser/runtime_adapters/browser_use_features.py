"""Bounded exact-target CDP diagnostics and emulation, with no public CDP escape.

Keep one instance per admitted target/CDP generation OUTSIDE session.state (the
session refresh replaces that dictionary). Admission/serialization stay with the
browser authority. Dispose on teardown; do not detach or disable shared domains.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import inspect
import json
import logging
import math
import re
import uuid
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, NotRequired, TypedDict


class ConsoleCommand(TypedDict):
    command: Literal["console"]
    operation: NotRequired[Literal["start", "list", "clear", "status"]]
    cursor: NotRequired[int]
    limit: NotRequired[int]


class NetworkCommand(TypedDict):
    command: Literal["network"]
    kind: NotRequired[Literal["list", "response_body"]]
    cursor: NotRequired[int]
    limit: NotRequired[int]
    request_id: NotRequired[str]
    offset: NotRequired[int]
    max_chars: NotRequired[int]


class EmulateCommand(TypedDict):
    command: Literal["emulate"]
    color_scheme: NotRequired[Literal["light", "dark", "no-preference"]]
    width: NotRequired[int]
    height: NotRequired[int]
    device_scale_factor: NotRequired[float]
    mobile: NotRequired[bool]
    touch: NotRequired[bool]
    user_agent: NotRequired[str | None]
    reset: NotRequired[bool]


FeatureCommand = ConsoleCommand | NetworkCommand | EmulateCommand
FeatureResult = dict[str, Any]
ENTRY_LIMIT = 500
CONSOLE_BYTES = 2 * 1024 * 1024
NETWORK_BYTES = 4 * 1024 * 1024
MESSAGE_CHARS = 65536
PAGE_BYTES = 256 * 1024
BODY_BYTES = 1024 * 1024
COMMAND_SECONDS = 5.0
NETWORK_BUFFER_BYTES = 8 * 1024 * 1024
_EVENTS = ("Runtime.consoleAPICalled", "Runtime.exceptionThrown", "Network.requestWillBeSent",
           "Network.responseReceived", "Network.loadingFinished", "Network.loadingFailed",
           "Page.frameNavigated", "Page.navigatedWithinDocument",
           "Target.detachedFromTarget", "Target.targetDestroyed", "Inspector.detached")
from kait_os_main.contracts.browser.emulation import MOBILE_DEFAULT
from kait_os_main.services.browser.runtime_adapters.browser_use_emulation import (
    BRANDS_UNAVAILABLE,
    mobile_bundle_overrides,
    observe_user_agent_metadata,
    read_emulation_state,
    read_user_agent_baseline,
    verify_emulation,
)

logger = logging.getLogger(__name__)
_SECRET = re.compile(r"^(authorization|proxy-authorization|cookie|cookie2|set-cookie|set-cookie2|x-api-key)$", re.I)


def _fail(code: str, message: str, **extra: Any) -> FeatureResult:
    return {"success": False, "error_code": code, "error": message, **extra}


def _clip(value: Any, limit: int = 4096) -> str:
    return str(value if value is not None else "")[:limit]


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _headers(value: Any) -> tuple[dict[str, str], bool]:
    result: dict[str, str] = {}
    size, truncated = 0, False
    for count, (key, raw) in enumerate((value if isinstance(value, dict) else {}).items()):
        key = str(key)
        text = "[REDACTED]" if _SECRET.fullmatch(key) else _clip(raw, 2048)
        size += len(key) + len(text)
        if count >= 64 or size > 8192:
            truncated = True
            break
        result[key[:256]] = text
        truncated |= len(str(raw)) > 2048 and not bool(_SECRET.fullmatch(key))
    return result, truncated


def _int(value: Any, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _row_matches(row: dict[str, Any], c: Any) -> bool:
    """Shared console/network list filter; keep identical to Desktop automationFeatures.ts."""
    is_console = "message" in row
    if c.get("errors_only"):
        if is_console:
            if row.get("kind") != "page_error" and row.get("level") not in ("error", "assert"):
                return False
        elif row.get("state") != "failed" and not (type(row.get("status")) is int and row["status"] >= 400):
            return False
    needle = c.get("contains")
    if needle:
        haystacks = (row.get("message"), row.get("source")) if is_console else (row.get("url"),)
        if not any(isinstance(text, str) and needle.lower() in text.lower() for text in haystacks):
            return False
    return True


def _validate(c: Any) -> FeatureResult | None:
    fields = {"console": {"command", "operation", "cursor", "limit", "contains", "errors_only"},
              "network": {"command", "kind", "cursor", "limit", "request_id", "offset", "max_chars", "contains", "errors_only"},
              "emulate": {"command", "color_scheme", "width", "height", "device_scale_factor", "mobile", "touch", "user_agent", "reset"}}
    if not isinstance(c, dict) or not isinstance(c.get("command"), str):
        return _fail("browser_feature_invalid", "Command must be an object with a command")
    name = c["command"]
    if name not in fields or set(c) - fields[name]:
        return _fail("browser_feature_invalid", "Unknown command or field")
    if name != "emulate":
        if "cursor" in c and not _int(c["cursor"], 0, 2**53 - 1):
            return _fail("browser_feature_invalid", "cursor must be a nonnegative integer")
        if "limit" in c and not _int(c["limit"], 1, 100):
            return _fail("browser_feature_invalid", "limit must be 1..100")
        if name == "console" and c.get("operation", "list") not in ("start", "list", "clear", "status"):
            return _fail("browser_feature_invalid", "Invalid console operation")
        if "contains" in c or "errors_only" in c:
            if (c.get("operation", "list") if name == "console" else c.get("kind", "list")) != "list":
                return _fail("browser_feature_invalid", "contains/errors_only apply only to list")
            if "contains" in c and (not isinstance(c["contains"], str) or not 1 <= len(c["contains"]) <= 200 or not c["contains"].strip()):
                return _fail("browser_feature_invalid", "contains must be a non-blank string of at most 200 characters")
            if "errors_only" in c and type(c["errors_only"]) is not bool:
                return _fail("browser_feature_invalid", "errors_only must be boolean")
        if name == "network":
            if c.get("kind", "list") not in ("list", "response_body"):
                return _fail("browser_feature_invalid", "Invalid network kind")
            if c.get("kind") == "response_body":
                if not isinstance(c.get("request_id"), str) or not 1 <= len(c["request_id"]) <= 160:
                    return _fail("browser_feature_invalid", "response_body requires request_id")
                if "cursor" in c or "limit" in c:
                    return _fail("browser_feature_invalid", "Body retrieval cannot be combined with list pagination")
            elif any(k in c for k in ("request_id", "offset", "max_chars")):
                return _fail("browser_feature_invalid", "Body fields require kind=response_body")
            if "offset" in c and not _int(c["offset"], 0, BODY_BYTES * 2):
                return _fail("browser_feature_invalid", "Invalid body offset")
            if "max_chars" in c and not _int(c["max_chars"], 1, 65536):
                return _fail("browser_feature_invalid", "max_chars must be 1..65536")
    else:
        if "color_scheme" in c and c["color_scheme"] not in ("light", "dark", "no-preference"):
            return _fail("browser_feature_invalid", "Invalid color_scheme")
        if any(k in c and type(c[k]) is not bool for k in ("mobile", "touch", "reset")):
            return _fail("browser_feature_invalid", "mobile, touch, reset must be boolean")
        if ("width" in c) != ("height" in c):
            return _fail("browser_feature_invalid", "width and height are required together")
        if "width" in c and (not _int(c["width"], 1, 8192) or not _int(c["height"], 1, 8192)):
            return _fail("browser_feature_invalid", "Viewport dimensions must be 1..8192")
        if "device_scale_factor" in c:
            scale = c["device_scale_factor"]
            if type(scale) not in (int, float) or not math.isfinite(scale) or not 0.5 <= scale <= 3:
                return _fail("browser_feature_invalid", "device_scale_factor must be 0.5..3")
        ua = c.get("user_agent")
        if ua is not None and (not isinstance(ua, str) or len(ua) > 2048 or any(ch in ua for ch in "\r\n\0")):
            return _fail("browser_feature_invalid", "Invalid user_agent")
        if c.get("reset") and len(c) != 2:
            return _fail("browser_feature_invalid", "reset cannot be combined with overrides")
        if not c.get("reset") and not set(c) - {"command", "reset"}:
            return _fail("browser_feature_invalid", "Provide an override or reset=true")
    return None


class _EventSlot:
    """Preserve installed cdp_use's single callback slot; restore only our wrapper.

    Its generated register.Domain.event() replaces callbacks. The pinned client
    has no callback getter/token removal API. Isolate its inspected registry seam
    here and fail closed if incompatible, rather than overwrite HAR/watchdogs.
    """
    def __init__(self, registry: Any, method: str) -> None:
        self.registry, self.method = registry, method
        self.previous = registry._handlers.get(method)
        self.subscribers: dict[str, Callable[..., None]] = {}

        async def wrapper(params: Any, session_id: str | None = None) -> None:
            try:
                if self.previous:
                    result = self.previous(params, session_id)
                    if inspect.isawaitable(result):
                        await result
            finally:
                for callback in tuple(self.subscribers.values()):
                    callback(params, session_id)
        self.wrapper = wrapper
        registry.register(method, wrapper)

    def intact(self) -> bool:
        return self.registry._handlers.get(self.method) is self.wrapper


_SLOTS: weakref.WeakKeyDictionary[Any, dict[str, _EventSlot]] = weakref.WeakKeyDictionary()


class BrowserUseFeatures:
    def __init__(self, cdp_client: Any, *, session_id: str, target_id: str,
                 is_current: Callable[[], bool], baseline: dict[str, Any] | None = None,
                 mobile_bundle: bool = False) -> None:
        if not session_id or not target_id:
            raise ValueError("An admitted exact CDP target/session is required")
        self._client, self._session_id, self.target_id = cdp_client, session_id, target_id
        self._is_current = is_current
        # Decision D7: only KAIT's own disposable browser gets the whole device
        # bundle; the owner's real browser keeps its user agent and touch model.
        self._mobile_bundle = bool(mobile_bundle)
        self._baseline = copy.deepcopy(baseline or {})
        self._metrics = copy.deepcopy(self._baseline.get("viewport"))
        self.observation_id = str(uuid.uuid4())
        self.observing_since: str | None = None
        self._console: deque[dict[str, Any]] = deque()
        self._requests: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._native_ids: dict[str, str] = {}
        # Per-row serialized size: re-serializing every row on every network event
        # is quadratic and blocks the whole CDP event loop on a busy page.
        self._request_bytes: dict[str, int] = {}
        self._slots: list[_EventSlot] = []
        self._seq = self._console_bytes = self._console_dropped = self._network_dropped = self._network_bytes = 0
        self._disposed = self._started = self._busy = self._poisoned = False
        self._document_url: str | None = None
        self._console_document_url: str | None = None
        self._dispose_reason: str | None = None
        self._startup_lock = asyncio.Lock()

    @classmethod
    async def for_session(cls, browser_session: Any, *, target_id: str,
                          is_current: Callable[[], bool], baseline: dict[str, Any] | None = None,
                          mobile_bundle: bool = False) -> BrowserUseFeatures:
        """Use browser_use's actual pooled sender, without changing agent focus."""
        cdp = await browser_session.get_or_create_cdp_session(target_id, focus=False)
        if cdp.target_id != target_id:
            raise ValueError("CDP returned a different target")
        return cls(cdp.cdp_client, session_id=cdp.session_id, target_id=target_id,
                   is_current=is_current, baseline=baseline, mobile_bundle=mobile_bundle)

    def _current(self) -> bool:
        return not self._disposed and not self._poisoned and self._is_current()

    @property
    def observing(self) -> bool:
        """True while this instance is attached and delivering events."""
        return self._started and not self._disposed and not self._poisoned

    def liveness_failure(self, *, cdp_client: object, pooled_target_for: Callable[[str], str | None] | None) -> str | None:
        """Why this observation can no longer be trusted, or None while it is live.

        A detach event is the fast path; the pool lookup is the safety net for a
        relay reconnect or a missed event, where the rows would otherwise stop
        growing while every answer still said success.
        """
        if self._disposed:
            return self._dispose_reason or "observation_disposed"
        if self._poisoned:
            return "observation_timed_out"
        if self._client is not cdp_client:
            return "cdp_client_replaced"
        if pooled_target_for is not None and pooled_target_for(self._session_id) != self.target_id:
            return "cdp_session_detached"
        return None

    def _metadata(self) -> dict[str, Any]:
        return {"target_id": self.target_id, "observation_id": self.observation_id,
                "observing_since": self.observing_since, "historical_complete": False,
                "history_note": "Events delivered since observing_since, kept across this tab's navigations up to the buffer limits; pre-attachment history and an older document's response bodies are unavailable", "scope": "exact_target"}

    def dispose(self, reason: str | None = None) -> None:
        if self._disposed:
            return
        self._dispose_reason = reason
        self._disposed = True
        for slot in self._slots:
            slot.subscribers.pop(self.observation_id, None)
            if not slot.subscribers:
                if slot.intact():
                    if slot.previous is None:
                        slot.registry.unregister(slot.method)
                    else:
                        slot.registry.register(slot.method, slot.previous)
                table = _SLOTS.get(slot.registry, {})
                if table.get(slot.method) is slot:
                    table.pop(slot.method, None)
                if not table:
                    _SLOTS.pop(slot.registry, None)
        self._slots.clear()
        self._console.clear()
        self._requests.clear()
        self._native_ids.clear()
        self._request_bytes.clear()
        self._console_bytes = self._network_bytes = 0

    async def _send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if not self._current():
            raise RuntimeError("Exact target is no longer current")
        domain, name = method.split(".", 1)
        sender = getattr(getattr(self._client.send, domain), name)
        try:
            result = await asyncio.wait_for(sender(params=params or {}, session_id=self._session_id), COMMAND_SECONDS)
        except (TimeoutError, asyncio.CancelledError):
            self._poisoned = True
            self.dispose()
            raise
        if not self._current():
            raise RuntimeError("Exact target changed during native command")
        return result

    async def start(self) -> FeatureResult:
        async with self._startup_lock:
            if not self._current():
                self.dispose()
                return _fail("browser_feature_target_stale", "Exact target is no longer current")
            if self._started:
                if not all(slot.intact() for slot in self._slots):
                    self.dispose()
                    return _fail("browser_feature_observer_replaced", "CDP observer replaced; rebind this exact target")
                return {"success": True, **self._metadata()}
            try:
                registry = getattr(self._client, "_event_registry", None)
                if not isinstance(getattr(registry, "_handlers", None), dict):
                    raise RuntimeError("Installed CDP event registry cannot preserve existing observers")
                self.observing_since = datetime.now(UTC).isoformat()
                table = _SLOTS.setdefault(registry, {})
                for method in _EVENTS:
                    slot = table.get(method)
                    if slot is not None and not slot.intact():
                        raise RuntimeError("CDP observer changed during subscription")
                    if slot is None:
                        slot = table[method] = _EventSlot(registry, method)
                    slot.subscribers[self.observation_id] = lambda p, s, m=method: self._event(m, p, s)
                    self._slots.append(slot)
                await self._send("Runtime.enable")
                await self._send("Network.enable", {"maxTotalBufferSize": NETWORK_BUFFER_BYTES,
                                                   "maxResourceBufferSize": BODY_BYTES, "maxPostDataSize": 0})
                try:
                    # Committed navigations are what stamp a console row's document.
                    # Browser-Use already enables Page on its pooled sessions, so this
                    # is normally a no-op; without it rows simply carry no document_url.
                    await self._send("Page.enable")
                except (TimeoutError, asyncio.CancelledError):
                    raise
                except Exception:
                    logger.debug("Page domain unavailable; console rows carry no document boundary", exc_info=True)
                self._started = True
                return {"success": True, **self._metadata()}
            except asyncio.CancelledError:
                self.dispose()
                raise
            except Exception as exc:
                self.dispose()
                return _fail("browser_feature_unavailable", _clip(exc), **self._metadata())

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def _event(self, method: str, params: Any, session_id: str | None) -> None:
        if not self._current():
            self.dispose()
            return
        p = params if isinstance(params, dict) else {}
        if method == "Target.detachedFromTarget" and p.get("sessionId") == self._session_id:
            self.dispose("cdp_session_detached")
            return
        if method == "Target.targetDestroyed" and p.get("targetId") == self.target_id:
            self.dispose("target_destroyed")
            return
        if session_id != self._session_id:
            return
        if method == "Inspector.detached":
            self.dispose("inspector_detached")
            return
        if method.startswith("Page."):
            self._note_document(method, p)
            return
        if method.startswith("Runtime."):
            args = p.get("args") if isinstance(p.get("args"), list) else []
            details = p.get("exceptionDetails") or {}
            if method == "Runtime.exceptionThrown":
                raw = str((details.get("exception") or {}).get("description") or details.get("text") or "JavaScript exception")
            else:
                def text(a: dict[str, Any]) -> str:
                    if "value" in a:
                        return a["value"] if isinstance(a["value"], str) else json.dumps(a["value"], ensure_ascii=False)
                    return str(a.get("unserializableValue", a.get("description", a.get("type", ""))))
                raw = " ".join(text(a) for a in args[:100])
            frames = (p.get("stackTrace") or {}).get("callFrames") or []
            frame = frames[0] if frames else {}
            message = raw[:MESSAGE_CHARS]
            # Escaped JSON may expand control characters sixfold; keep each
            # serialized message below its page budget and report truncation.
            while _size(message) > 96 * 1024:
                message = message[:int(len(message) * 0.75)]
            row = {"seq": self._next(), "kind": "page_error" if method == "Runtime.exceptionThrown" else "console",
                   "level": p.get("type", "error"), "message": message,
                   "truncated": len(message) < len(raw) or len(args) > 100,
                   "timestamp": p.get("timestamp"), "source": _clip(frame.get("url", details.get("url"))),
                   "line": frame.get("lineNumber", details.get("lineNumber"))}
            if self._document_url != self._console_document_url:
                # Only at a document boundary: repeating it on every row costs tokens.
                row["document_url"] = self._document_url
                self._console_document_url = self._document_url
            self._console.append(row)
            self._console_bytes += _size(row)
            while len(self._console) > ENTRY_LIMIT or self._console_bytes > CONSOLE_BYTES:
                self._console_bytes -= _size(self._console.popleft())
                self._console_dropped += 1
            return
        if not method.startswith("Network."):
            return
        raw_id = p.get("requestId")
        if not isinstance(raw_id, str) or not 1 <= len(raw_id) <= 512:
            return
        previous_id = self._native_ids.get(raw_id, "")
        row = self._requests.get(previous_id)
        if method == "Network.requestWillBeSent":
            if row is not None:
                row.update(state="redirected", seq=self._next())
                if p.get("redirectResponse"):
                    row["status"] = p["redirectResponse"].get("status")
                    row["response_headers"] = _headers(p["redirectResponse"].get("headers"))[0]
                self._resize(previous_id, row)
            request = p.get("request") or {}
            request_headers, truncated = _headers(request.get("headers"))
            seq = self._next()
            request_id = f"{self.observation_id}:{seq}"
            row = {"request_id": request_id, "native_id": raw_id, "seq": seq,
                   "url": _clip(request.get("url"), 8192), "method": _clip(request.get("method"), 32),
                   # CDP's own documentURL: which document this request belongs to.
                   "document_url": _clip(p.get("documentURL"), 8192),
                   "resource_type": _clip(p.get("type"), 64), "state": "pending",
                   "request_headers": request_headers, "headers_truncated": truncated, "timestamp": p.get("timestamp")}
            self._requests[request_id] = row
            self._native_ids[raw_id] = request_id
            self._resize(request_id, row)
        elif row is not None:
            row["seq"] = self._next()
            if method == "Network.responseReceived":
                response = p.get("response") or {}
                response_headers, truncated = _headers(response.get("headers"))
                row.update(status=response.get("status"), mime_type=_clip(response.get("mimeType"), 256),
                           response_headers=response_headers, headers_truncated=row["headers_truncated"] or truncated,
                           from_disk_cache=bool(response.get("fromDiskCache")))
            elif method == "Network.loadingFinished":
                row.update(state="finished", encoded_bytes=p.get("encodedDataLength"))
            else:
                row.update(state="failed", error=_clip(p.get("errorText")))
            self._resize(previous_id, row)
        while len(self._requests) > ENTRY_LIMIT or self._network_bytes > NETWORK_BYTES:
            request_id, evicted = self._requests.popitem(last=False)
            self._network_bytes -= self._request_bytes.pop(request_id, 0)
            if self._native_ids.get(evicted["native_id"]) == request_id:
                self._native_ids.pop(evicted["native_id"], None)
            self._network_dropped += 1

    def _resize(self, request_id: str, row: dict[str, object]) -> None:
        """Keep the network byte total incremental (console already works this way)."""
        size = _size(row)
        self._network_bytes += size - self._request_bytes.get(request_id, 0)
        self._request_bytes[request_id] = size

    def _note_document(self, method: str, p: dict[str, object]) -> None:
        """Stamp console rows with the committed document only.

        A request that is merely starting can still be cancelled, answer 204 or
        turn into a download, so requestWillBeSent is not a document boundary.
        """
        if method == "Page.frameNavigated":
            frame = p.get("frame") if isinstance(p.get("frame"), dict) else {}
            if frame.get("parentId"):
                return
            self._document_url = _clip(frame.get("url"), 8192) or None
        elif method == "Page.navigatedWithinDocument":
            if p.get("frameId") not in (None, self.target_id):
                return
            self._document_url = _clip(p.get("url"), 8192) or None

    def _page(self, rows: list[dict[str, Any]], c: Any, dropped: int) -> FeatureResult:
        cursor = c.get("cursor", 0)
        # Filter before limit/byte cut so has_more and next_cursor describe matches.
        candidates = sorted((r for r in rows if r["seq"] > cursor and _row_matches(r, c)), key=lambda r: r["seq"])
        items: list[dict[str, Any]] = []
        size = 0
        for row in candidates:
            safe = {k: v for k, v in row.items() if k != "native_id"}
            n = _size(safe)
            if len(items) >= c.get("limit", 50) or items and size + n > PAGE_BYTES:
                break
            items.append(copy.deepcopy(safe))
            size += n
        return {"success": True, **self._metadata(), "items": items,
                "next_cursor": items[-1]["seq"] if items else cursor, "has_more": len(items) < len(candidates),
                "dropped": dropped, "oldest_cursor": min((r["seq"] for r in rows), default=None)}

    async def _body(self, c: Any) -> FeatureResult:
        row = self._requests.get(c["request_id"])
        if row is None:
            return _fail("browser_network_request_unknown", "Unknown, expired or cross-target request_id")
        if row["state"] != "finished":
            return _fail("browser_network_body_unavailable", f"Response body is {row['state']}")
        try:
            result = await self._send("Network.getResponseBody", {"requestId": row["native_id"]})
            if self._requests.get(c["request_id"]) is not row or self._native_ids.get(row["native_id"]) != c["request_id"]:
                return _fail("browser_network_request_expired", "Request changed during body retrieval")
            value = result.get("body", "")
            if not isinstance(value, str):
                return _fail("browser_network_body_unavailable", "CDP returned an invalid body")
            encoded = bool(result.get("base64Encoded"))
            if len(value) > BODY_BYTES * 2:
                return _fail("browser_network_body_too_large", "Response exceeds the 1 MiB body budget")
            size = len(base64.b64decode(value, validate=True)) if encoded else len(value.encode("utf-8"))
            if size > BODY_BYTES:
                return _fail("browser_network_body_too_large", "Response exceeds the 1 MiB body budget", byte_length=size)
            offset = c.get("offset", 0)
            if offset > len(value):
                return _fail("browser_feature_invalid", "offset exceeds response length")
            part = value[offset:offset + c.get("max_chars", 16384)]
            return {"success": True, **self._metadata(), "request_id": c["request_id"], "body": part,
                    "base64_encoded": encoded, "byte_length": size, "total_chars": len(value), "offset": offset,
                    "next_offset": offset + len(part), "has_more": offset + len(part) < len(value),
                    "offset_unit": "unicode_code_points_of_returned_encoding"}
        except Exception as exc:
            return _fail("browser_feature_timeout" if self._poisoned else "browser_network_body_unavailable", _clip(exc))

    def _emulation_side_effects(
        self,
        applied: list[str],
        *,
        scheme: object,
        touch_enabled: bool,
        user_agent: str,
    ) -> dict[str, object]:
        """Contract C5: name every override this call left on the tab, in Desktop's shape."""
        effects: dict[str, object] = {
            "scope": "kait_disposable_tab" if self._mobile_bundle else "owner_browser_tab",
            "device_metrics": ("overridden" if self._metrics else "cleared") if "viewport" in applied else "unchanged",
            "user_agent": ("overridden" if user_agent else "cleared") if "user_agent" in applied else "unchanged",
            "touch_emulation": ("enabled" if touch_enabled else "disabled") if "touch" in applied else "unchanged",
            "color_scheme": (str(scheme) if scheme else "cleared") if "color_scheme" in applied else "unchanged",
        }
        if "user_agent" in applied and user_agent:
            # The server the page talks to keeps seeing the old UA until the page
            # is reloaded; saying so beats a silent surprise.
            effects["server_user_agent_applies_after_reload"] = True
        return effects

    async def _ensure_user_agent_baseline(self) -> None:
        """Contract C5: UA-CH brands come from the baseline, so read this browser's own.

        Read once, before any override replaces them, and kept on the baseline the way
        the viewport and user agent are: the Android metadata then carries the brands
        of the Chrome that is actually running instead of an empty list.
        """
        if "brands" in self._baseline:
            return
        self._baseline.update(await read_user_agent_baseline(self._send, self.target_id))

    async def _emulate(self, c: Any) -> FeatureResult:
        reset = c.get("reset", False)
        bundle: dict[str, object] = {}
        bundle_effects: list[str] = []
        ua_metadata: dict[str, object] | None = None
        if not reset and c.get("mobile") is True and self._mobile_bundle:
            await self._ensure_user_agent_baseline()
            bundle, bundle_effects, failure = await mobile_bundle_overrides(
                self._send, self.target_id, c, self._baseline
            )
            if failure is not None:
                return failure
        next_metrics = copy.deepcopy(self._baseline.get("viewport") if reset else self._metrics)
        if not reset and "width" in c:
            next_metrics = {"width": c["width"], "height": c["height"],
                            "device_scale_factor": c.get("device_scale_factor", (self._metrics or {}).get("device_scale_factor", 1)),
                            "mobile": c.get("mobile", (self._metrics or {}).get("mobile", False))}
        elif not reset and "metrics" in bundle:
            next_metrics = dict(bundle["metrics"])
        elif next_metrics and not reset:
            for k in ("device_scale_factor", "mobile"):
                if k in c:
                    next_metrics[k] = c[k]
        change_metrics = reset or "metrics" in bundle or any(k in c for k in ("width", "mobile", "device_scale_factor"))
        if change_metrics and not reset and not next_metrics:
            return _fail("browser_feature_invalid", "width and height are required before mobile/device_scale_factor")
        if next_metrics and next_metrics["width"] * next_metrics["height"] * next_metrics["device_scale_factor"] ** 2 > 33554432:
            return _fail("browser_feature_invalid", "Viewport exceeds 32-megapixel budget")
        applied: list[str] = []
        expected: dict[str, object] = {}
        scheme: object = None
        touch_enabled = False
        user_agent_value = ""
        try:
            if reset or "color_scheme" in c:
                scheme = self._baseline.get("color_scheme") if reset else c["color_scheme"]
                await self._send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": scheme}] if scheme else []})
                applied.append("color_scheme")
            if change_metrics:
                if next_metrics:
                    # Chromium applies width/height to the page viewport but leaves window.screen at
                    # the host monitor unless the emulated screen is named too (measured 2026-12-18:
                    # mobile:false 900x600 gave innerWidth 900 and screen.width 1920, so verification
                    # failed on a working override). Same fix as Desktop's automationFeatures.ts.
                    await self._send("Emulation.setDeviceMetricsOverride", {"width": next_metrics["width"], "height": next_metrics["height"],
                                                                          "deviceScaleFactor": next_metrics["device_scale_factor"], "mobile": next_metrics["mobile"],
                                                                          "screenWidth": next_metrics["width"], "screenHeight": next_metrics["height"]})
                    expected["device_pixel_ratio"] = next_metrics["device_scale_factor"]
                    expected["screen_width"] = next_metrics["width"]
                else:
                    await self._send("Emulation.clearDeviceMetricsOverride")
                self._metrics = next_metrics
                applied.append("viewport")
            if reset or "touch" in c or "touch" in bundle:
                enabled = bool(self._baseline.get("touch")) if reset else bool(c.get("touch", bundle.get("touch")))
                touch_enabled = enabled
                # A phone viewport carries a phone's touch points, however the caller
                # asked for touch; turning it off hands the device's own count back,
                # and that number is not ours to predict.
                points = int(MOBILE_DEFAULT["max_touch_points"]) if enabled and bool((next_metrics or {}).get("mobile")) else 1
                await self._send("Emulation.setTouchEmulationEnabled", {"enabled": enabled, "maxTouchPoints": points})
                if enabled:
                    expected["max_touch_points"] = points
                applied.append("touch")
            if reset or "user_agent" in c or "user_agent" in bundle:
                ua = self._baseline.get("user_agent", "") if reset else (
                    c["user_agent"] if c.get("user_agent") is not None else bundle.get("user_agent", "")
                )
                override: dict[str, object] = {"userAgent": ua}
                if not reset and "user_agent_metadata" in bundle and c.get("user_agent") is None:
                    # Built fresh for this call and sent immediately; no copy is owed.
                    override["userAgentMetadata"] = bundle["user_agent_metadata"]
                await self._send("Emulation.setUserAgentOverride", override)
                user_agent_value = str(ua or "")
                if ua:
                    expected["user_agent"] = ua
                applied.append("user_agent")
                if "userAgentMetadata" in override:
                    # Re-read what the page now reports: a metadata override that did
                    # not land leaves navigator.userAgentData.brands empty, and only
                    # asking the page again can tell that from a page that never says.
                    ua_metadata = await observe_user_agent_metadata(
                        self._send, self.target_id, override["userAgentMetadata"],
                        source=str(self._baseline.get("brands_source") or BRANDS_UNAVAILABLE),
                    )
            verification = verify_emulation(
                expected, await read_emulation_state(self._send, self.target_id)
            ) if applied else {"verification": "unobservable", "observed": {}, "verified": [], "unverified": []}
            effects = self._emulation_side_effects(
                applied, scheme=scheme, touch_enabled=touch_enabled, user_agent=user_agent_value,
            )
            viewport = copy.deepcopy(self._metrics)
            notice: dict[str, object] = {"mobile_bundle": "full_device"} if bundle_effects else {}
            if ua_metadata is not None:
                notice["user_agent_metadata"] = ua_metadata
            # Verification is the re-read, never the protocol acknowledgement, and a
            # probe we could not read only clears a call that had nothing to prove.
            if verification["unverified"]:
                return _fail("browser_emulation_unverified",
                             "Emulation was applied but the page does not report "
                             + ", ".join(str(fact) for fact in verification["unverified"]),
                             **self._metadata(), applied=applied, reset=reset,
                             viewport=viewport, expected=expected, **verification,
                             **notice, side_effects=effects, sideEffectStarted=True, side_effect_started=True,
                             dispatch_state="unknown" if self._poisoned else "applied_unverified",
                             recovery={"safe_retry": True, "hint": (
                                 "The overrides were sent; re-read the page or repeat the command. "
                                 "A page may need a reload before it reports them.")})
            return {"success": True, **self._metadata(), "applied": applied, "reset": reset,
                    "viewport": viewport, **verification,
                    "side_effects": effects, **notice}
        except Exception as exc:
            return _fail("browser_feature_timeout" if self._poisoned else "browser_emulation_failed", _clip(exc),
                         applied=applied, sideEffectStarted=True, side_effect_started=True,
                         dispatch_state="unknown" if self._poisoned else "partially_applied",
                         side_effects=self._emulation_side_effects(
                             applied, scheme=scheme, touch_enabled=touch_enabled, user_agent=user_agent_value),
                         recovery={"safe_retry": True, "hint": (
                             "Observe exact target before retry; reset restores supplied baseline, "
                             "otherwise clears overrides")})

    async def dispatch(self, command: FeatureCommand) -> FeatureResult:
        invalid = _validate(command)
        if invalid:
            return invalid
        if not self._current():
            self.dispose()
            return _fail("browser_feature_target_stale", "Exact target is no longer current")
        if self._busy:
            return _fail("browser_feature_busy", "One feature command is already in flight")
        if command["command"] == "network" and command.get("request_id") and command["request_id"] not in self._requests:
            return _fail("browser_network_request_unknown", "Unknown, expired or cross-target request_id")
        self._busy = True
        try:
            ready = await self.start()
            if not ready["success"]:
                return ready
            if command["command"] == "console":
                operation = command.get("operation", "list")
                if operation == "clear":
                    self._console.clear()
                    self._console_bytes = self._console_dropped = 0
                if operation != "list":
                    return {"success": True, **self._metadata(), "operation": operation, "observing": self._started,
                            "count": len(self._console), "cursor": self._seq, "dropped": self._console_dropped}
                return self._page(list(self._console), command, self._console_dropped)
            if command["command"] == "network":
                return await self._body(command) if command.get("request_id") else self._page(list(self._requests.values()), command, self._network_dropped)
            return await self._emulate(command)
        finally:
            self._busy = False


async def dispatch_browser_use_feature(features: BrowserUseFeatures, command: Literal["console", "network", "emulate"],
                                       params: dict[str, Any] | None = None) -> FeatureResult:
    """Adapter convenience; command always overrides any untrusted params field."""
    return await features.dispatch({**(params or {}), "command": command})  # type: ignore[arg-type]


def dispose_browser_use_session_features(session: Any) -> None:
    """Synchronously release this module's per-session cache before CDP teardown.

    The adapter owns session._browser_automation_features keyed by target_id. Pop
    entries before disposing so callbacks cannot re-enter a stale instance; never
    changes focus, stops CDP, or clears any unrelated Browser-Use watcher. Safe to
    invoke repeatedly.
    """
    for task in tuple(getattr(session, "_browser_observation_tasks", {}).values() or ()):
        if not task.done():
            task.cancel()
    cache = getattr(session, "_browser_automation_features", None)
    if not isinstance(cache, dict):
        return
    for key in tuple(cache):
        feature = cache.pop(key, None)
        if feature is not None:
            feature.dispose("session_teardown")
