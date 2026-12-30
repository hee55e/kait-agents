"""Live view: the owner's own browser screen, shared over the session stream that already exists.

A live view is not a new channel and not a new permission. The desktop renderer already holds
one authenticated control WebSocket per visible Chromium viewport. A frame travels as an
`event` message on that socket and is relayed into the same session event stream the viewport
already publishes. The socket's own scope check decided who may speak; nothing here grants
access, and nothing here decides whether a human gate is present.

Why this shape:

* The frame is *latest-wins*. A screen is only ever worth showing as its newest frame, so a
  queued older frame is dropped rather than delivered as a backlog. A backlog is what makes a
  phone show a stale login form while the desktop is already on the next page.
* The frame is bounded. A control socket is not a media pipe, so an oversized or malformed
  frame is refused here instead of being queued and multiplied downstream.

The owner's model is that Aria does not solve a human gate: it shows the screen and asks.
So this module carries pixels and the fact of their capture, and nothing about verdicts.
"""

from __future__ import annotations

from typing import Any

# Renderer -> backend, on the existing control socket.
LIVE_FRAME_EVENT = "live_frame"
# Backend -> session stream. The `browser_` prefix is what the viewport SSE route already
# recognises, so this rides the existing wrapping instead of adding a route.
LIVE_FRAME_STREAM_TYPE = "browser_live_frame"

# ~1.1 MB of binary once decoded. A JPEG frame of a browser viewport is far below this;
# the bound exists so a misbehaving producer cannot fill the session queue.
MAX_FRAME_IMAGE_CHARS = 1_500_000
# Frames beyond this are refused rather than clamped: a silently resized frame would make
# tap coordinates disagree with the pixels the owner is looking at.
MAX_FRAME_EDGE_PX = 8192

_ALLOWED_IMAGE_PREFIXES = ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,")


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and value.is_integer():
        return int(value) if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def normalize_live_frame(payload: Any) -> dict[str, Any] | None:
    """Return a frame that is worth showing, or ``None`` when it must not be relayed.

    Refusing is deliberate. A frame whose size is unknown cannot be tapped accurately, and a
    frame the owner cannot tap accurately is worse than no frame: it invites a click that lands
    somewhere the owner did not aim at.
    """

    if not isinstance(payload, dict):
        return None

    image = payload.get("image") or payload.get("data_url") or payload.get("screenshot")
    if not isinstance(image, str):
        return None
    image = image.strip()
    if not image or len(image) > MAX_FRAME_IMAGE_CHARS:
        return None
    if not image.startswith(_ALLOWED_IMAGE_PREFIXES):
        return None

    width = _positive_int(payload.get("width"))
    height = _positive_int(payload.get("height"))
    if width is None or height is None:
        return None
    if width > MAX_FRAME_EDGE_PX or height > MAX_FRAME_EDGE_PX:
        return None

    frame: dict[str, Any] = {
        "image": image,
        "width": width,
        "height": height,
    }

    seq = payload.get("seq")
    if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
        frame["seq"] = seq

    # Metadata that lets the owner recognise what they are looking at without a second round
    # trip. Text only, bounded, and never interpreted as an instruction.
    for key in ("url", "title"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            frame[key] = value.strip()[:2048]

    captured_at = payload.get("captured_at") or payload.get("capturedAt")
    if isinstance(captured_at, str) and captured_at.strip():
        frame["captured_at"] = captured_at.strip()[:64]

    return frame


def build_live_frame_stream_event(*, viewport_id: str, frame: dict[str, Any]) -> dict[str, Any]:
    """Shape one relayed frame as a session-stream event.

    ``coalesce_key`` is carried in the event so the session queue can replace an older frame
    of the same viewport instead of delivering both.
    """

    return {
        "type": LIVE_FRAME_STREAM_TYPE,
        "viewport_id": str(viewport_id),
        "frame": frame,
        "coalesce_key": f"{LIVE_FRAME_STREAM_TYPE}:{viewport_id}",
    }


__all__ = [
    "LIVE_FRAME_EVENT",
    "LIVE_FRAME_STREAM_TYPE",
    "MAX_FRAME_IMAGE_CHARS",
    "MAX_FRAME_EDGE_PX",
    "normalize_live_frame",
    "build_live_frame_stream_event",
]
