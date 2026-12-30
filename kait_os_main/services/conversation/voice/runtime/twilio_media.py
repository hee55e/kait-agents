"""Twilio Media Streams wire protocol.

Twilio carries call audio as base64 mu-law at 8000 Hz mono over a WebSocket and
expects the same shape back.  This module is the codec for that wire format only
— no I/O and no session state — so the call driver can be exercised against
recorded frames instead of a real phone line.

Reference: twilio.com/docs/voice/media-streams/websocket-messages (2026-12-03).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

#: Twilio's fixed inbound media format.  ``start.mediaFormat`` always reports
#: these values, and sending anything else back is silently misplayed.
MULAW_ENCODING = "audio/x-mulaw"
MULAW_SAMPLE_RATE_HZ = 8000
MULAW_CHANNELS = 1
MULAW_BYTES_PER_SECOND = MULAW_SAMPLE_RATE_HZ * MULAW_CHANNELS

#: Twilio event names this codec understands.
EVENT_CONNECTED = "connected"
EVENT_START = "start"
EVENT_MEDIA = "media"
EVENT_STOP = "stop"
EVENT_MARK = "mark"
EVENT_DTMF = "dtmf"


@dataclass(frozen=True)
class TwilioStreamStart:
    """Metadata Twilio sends once, immediately after ``connected``."""

    stream_sid: str
    call_sid: str
    tracks: tuple[str, ...] = ()
    custom_parameters: dict[str, str] = field(default_factory=dict)
    encoding: str = MULAW_ENCODING
    sample_rate_hz: int = MULAW_SAMPLE_RATE_HZ
    channels: int = MULAW_CHANNELS

    @property
    def is_mulaw_8k_mono(self) -> bool:
        """Whether the stream matches the format our realtime session requests.

        A mismatch must be refused rather than relabelled: sending 16 kHz audio
        into an 8 kHz session produces chipmunk speech, not an error.
        """

        return (
            str(self.encoding).strip().lower() == MULAW_ENCODING
            and int(self.sample_rate_hz) == MULAW_SAMPLE_RATE_HZ
            and int(self.channels) == MULAW_CHANNELS
        )


def parse_start(frame: dict[str, Any]) -> TwilioStreamStart:
    """Read a ``start`` frame into a typed start record."""

    start = frame.get("start")
    if not isinstance(start, dict):
        raise ValueError("Twilio start frame is missing its 'start' object")

    stream_sid = str(start.get("streamSid") or frame.get("streamSid") or "").strip()
    if not stream_sid:
        raise ValueError("Twilio start frame is missing streamSid")

    media_format = start.get("mediaFormat")
    media_format = media_format if isinstance(media_format, dict) else {}
    raw_tracks = start.get("tracks")
    tracks = tuple(str(t) for t in raw_tracks) if isinstance(raw_tracks, list) else ()
    raw_params = start.get("customParameters")
    params = (
        {str(k): str(v) for k, v in raw_params.items()}
        if isinstance(raw_params, dict)
        else {}
    )

    return TwilioStreamStart(
        stream_sid=stream_sid,
        call_sid=str(start.get("callSid") or "").strip(),
        tracks=tracks,
        custom_parameters=params,
        encoding=str(media_format.get("encoding") or MULAW_ENCODING),
        sample_rate_hz=int(media_format.get("sampleRate") or MULAW_SAMPLE_RATE_HZ),
        channels=int(media_format.get("channels") or MULAW_CHANNELS),
    )


def decode_media_payload(frame: dict[str, Any]) -> bytes:
    """Decode one inbound ``media`` frame's base64 mu-law payload."""

    media = frame.get("media")
    if not isinstance(media, dict):
        return b""
    payload = media.get("payload")
    if not payload:
        return b""
    try:
        return base64.b64decode(str(payload), validate=True)
    except Exception as exc:  # noqa: BLE001 - a malformed frame must not kill the call
        raise ValueError("Twilio media payload is not valid base64") from exc


def build_media_frame(stream_sid: str, audio: bytes) -> dict[str, Any]:
    """Build the frame that plays ``audio`` back into the call."""

    return {
        "event": EVENT_MEDIA,
        "streamSid": stream_sid,
        "media": {"payload": base64.b64encode(bytes(audio)).decode("ascii")},
    }


def build_clear_frame(stream_sid: str) -> dict[str, Any]:
    """Build the barge-in frame.

    ``clear`` makes Twilio discard audio it has buffered but not yet played.
    Without it, stopping our own TTS still leaves the caller hearing the rest of
    a reply they just talked over.  Twilio does no server-side VAD, so this must
    be sent by whoever detected the interruption.
    """

    return {"event": "clear", "streamSid": stream_sid}


def build_mark_frame(stream_sid: str, name: str) -> dict[str, Any]:
    """Build a playback checkpoint frame.

    Twilio echoes the mark back once it has played past that point, which is the
    only way to learn what the caller actually heard.
    """

    return {"event": EVENT_MARK, "streamSid": stream_sid, "mark": {"name": str(name)}}


def audio_seconds(audio_bytes: int) -> float:
    """Convert a mu-law byte count to call seconds at Twilio's fixed rate."""

    return round(float(audio_bytes) / float(MULAW_BYTES_PER_SECOND), 3)


__all__ = [
    "EVENT_CONNECTED",
    "EVENT_DTMF",
    "EVENT_MARK",
    "EVENT_MEDIA",
    "EVENT_START",
    "EVENT_STOP",
    "MULAW_BYTES_PER_SECOND",
    "MULAW_CHANNELS",
    "MULAW_ENCODING",
    "MULAW_SAMPLE_RATE_HZ",
    "TwilioStreamStart",
    "audio_seconds",
    "build_clear_frame",
    "build_mark_frame",
    "build_media_frame",
    "decode_media_payload",
    "parse_start",
]
