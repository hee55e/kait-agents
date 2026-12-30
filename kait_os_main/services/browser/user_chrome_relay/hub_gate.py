"""The connector hub's HTTP gate: what may even open a WebSocket to ``/connector``.

Checked before the upgrade (``ConnectorHub._process_request``): ``Host`` must name the hub's own
loopback port (DNS rebinding), the path must be ``/connector``, it must be a WebSocket upgrade, and
``Origin`` must be one of the pinned connector extensions (the union over browsers; a pairing ticket
or a trust then narrows it to exactly one id). A closing hub and a full unauthenticated slot pool
answer 503. Refusals are small JSON bodies that name no secret.
"""

from __future__ import annotations

import http
import json
from urllib.parse import urlsplit

from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from . import hub_protocol as control
from .policy import EXTENSION_ID_PATTERN

LOOPBACK_HOST = "127.0.0.1"


def origin_extension_id(origin: str | None, allowed_extension_ids: frozenset[str]) -> str | None:
    """The pinned extension id an ``Origin`` header names, or None."""
    if not origin or not origin.startswith("chrome-extension://"):
        return None
    extension_id = origin.removeprefix("chrome-extension://")
    if not EXTENSION_ID_PATTERN.fullmatch(extension_id):
        return None
    return extension_id if extension_id in allowed_extension_ids else None


def json_response(status: int, payload: dict[str, object]) -> Response:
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


def gate_request(
    request: Request,
    *,
    port: int | None,
    allowed_extension_ids: frozenset[str],
    closing: bool,
    unauthenticated_full: bool,
) -> Response | None:
    """None lets the upgrade proceed; otherwise the refusal to send instead."""
    headers = request.headers
    if headers.get("Host") not in (f"{LOOPBACK_HOST}:{port}", f"localhost:{port}"):
        return json_response(403, {"error": "forbidden host"})
    if urlsplit(request.path).path != control.CONNECTOR_WS_PATH:
        return json_response(404, {"error": "not found"})
    if (headers.get("Upgrade") or "").lower() != "websocket":
        return json_response(426, {"error": "websocket upgrade required"})
    if origin_extension_id(headers.get("Origin"), allowed_extension_ids) is None:
        return json_response(403, {"error": "forbidden origin"})
    if closing:
        return json_response(503, {"error": "KAIT is shutting down"})
    if unauthenticated_full:
        return json_response(503, {"error": "too many connections waiting to authenticate"})
    return None


__all__ = ["LOOPBACK_HOST", "gate_request", "json_response", "origin_extension_id"]
