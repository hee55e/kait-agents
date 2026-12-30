"""Media duration probing for attachment ingest.

Why this exists
---------------
Audio understanding is billed and budgeted by duration, not by file size:

* ``gpt-6.3-astra`` costs ~600 context tokens per minute of audio (10/s)
* the provider bills 1,200 input tokens per minute (the 2x audio multiplier)

Before this module, an audio attachment reached the token counter as
``{"type": "inline_data", "mime_type": "audio/mpeg", "data": ...}`` with no
duration, so ``TokenCounter._resolve_duration_seconds`` returned ``None`` and
every model fell back to the flat ``_AUDIO_TOKEN_COST`` (512). A 20-minute clip
is ~12,000 tokens; counting it as 512 understates the prompt by ~23x, which is
the dangerous direction — it can push a request past the context window instead
of merely shrinking the usable budget.

So duration is measured once, at ingest, and recorded where the prompt builder
can find it later. The value is keyed by the runtime URL because that is the
only attachment identity that survives the upload response (the response schema
has fixed fields and cannot carry an extra one to the client).

Storage choice
--------------
A sidecar under ``<FILES_DIR>/.media_meta/`` rather than next to the media file:
the attachments directory is served over ``/files/`` and scanned for listings,
so a sibling ``.json`` would show up as a stray attachment. A dot-directory
keeps the metadata out of those surfaces while staying durable across process
restarts, which matters because history replay re-counts old messages.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from kait_os_main.core.config import Config

logger = logging.getLogger(__name__)

_MEDIA_META_DIR_NAME = ".media_meta"
_FFPROBE_TIMEOUT_SECONDS = 10
# Probe cost measured on this machine: ~171ms for a short wav. Anything close to
# the timeout means a hung binary, not a slow file, so the bound stays tight.
#
# One call reads duration and the audio stream shape together: the audio
# contract's per-request limit is on *decoded* audio, and a compressed file can
# sit under the upload limit while decoding past it. Re-probing for the shape
# would double the per-upload cost for a number we can read in the same pass.
_FFPROBE_MEDIA_ARGS = (
    "-v",
    "error",
    "-select_streams",
    "a:0",
    "-show_entries",
    "format=duration:stream=sample_rate,channels",
    "-of",
    "json",
)

# Decoded audio is counted as 16-bit PCM, the common decode target. A container
# that decodes to a wider sample would be undercounted by this factor; the
# provider's own ``audio_too_large`` remains the hard stop.
_DECODED_BYTES_PER_SAMPLE = 2

# In-process memo: the same clip is re-counted on every turn of a session, and a
# sidecar read per part per turn is avoidable I/O.
_DURATION_CACHE: dict[str, float] = {}
_DURATION_CACHE_MAX_ENTRIES = 512


def resolve_ffprobe_path() -> str | None:
    """Locate ffprobe without assuming the runtime process inherited our PATH."""
    override = (os.environ.get("KAIT_FFPROBE_PATH") or "").strip()
    if override and Path(override).exists():
        return override

    found = shutil.which("ffprobe")
    if found:
        return found

    local_appdata = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_appdata:
        packages = Path(local_appdata) / "Microsoft" / "WinGet" / "Packages"
        if packages.is_dir():
            for candidate in sorted(packages.glob("Gyan.FFmpeg*/**/bin/ffprobe.exe")):
                if candidate.exists():
                    return str(candidate)
    return None


def _probe_media(path: str | Path) -> dict[str, Any] | None:
    """Read duration and audio stream shape in one ffprobe call.

    Never raises: a missing binary, an unsupported container or a corrupt file
    must not fail an upload. The caller simply keeps the flat fallback cost.
    """
    file_path = Path(path)
    if not file_path.is_file():
        return None

    ffprobe = resolve_ffprobe_path()
    if not ffprobe:
        logger.warning("[MediaProbe] ffprobe unavailable; duration stays unknown for %s", file_path.name)
        return None

    try:
        completed = subprocess.run(
            [ffprobe, *_FFPROBE_MEDIA_ARGS, str(file_path)],
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "[MediaProbe] ffprobe timed out after %ss for %s",
            _FFPROBE_TIMEOUT_SECONDS,
            file_path.name,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - probing must never break ingest
        logger.warning("[MediaProbe] ffprobe failed for %s: %s", file_path.name, exc)
        return None

    if completed.returncode != 0:
        logger.warning(
            "[MediaProbe] ffprobe exit=%s for %s: %s",
            completed.returncode,
            file_path.name,
            (completed.stderr or "").strip()[-300:],
        )
        return None

    try:
        payload = json.loads((completed.stdout or "").strip() or "{}")
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None

    raw_format = payload.get("format")
    raw_duration = raw_format.get("duration") if isinstance(raw_format, dict) else None
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError):
        return None
    if duration <= 0:
        return None

    sample_rate = 0
    channels = 0
    streams = payload.get("streams")
    if isinstance(streams, list) and streams and isinstance(streams[0], dict):
        try:
            sample_rate = int(streams[0].get("sample_rate") or 0)
            channels = int(streams[0].get("channels") or 0)
        except (TypeError, ValueError):
            sample_rate = channels = 0

    return {
        "duration_seconds": duration,
        "sample_rate": sample_rate if sample_rate > 0 else None,
        "channels": channels if channels > 0 else None,
    }


def probe_duration_seconds(path: str | Path) -> float | None:
    """Read a media file's duration in seconds, or ``None`` when unmeasurable."""
    probed = _probe_media(path)
    return probed["duration_seconds"] if probed else None


def _decoded_audio_bytes(
    duration_seconds: float | None,
    sample_rate: int | None,
    channels: int | None,
) -> int | None:
    """Decoded PCM size of a recording, or ``None`` when the shape is unknown."""
    if not duration_seconds or duration_seconds <= 0:
        return None
    if not sample_rate or not channels:
        return None
    return int(round(float(duration_seconds) * int(sample_rate) * int(channels) * _DECODED_BYTES_PER_SAMPLE))


def _media_meta_dir() -> Path:
    return Path(Config.FILES_DIR).resolve() / _MEDIA_META_DIR_NAME


def _meta_path_for_url(url: str) -> Path | None:
    normalized = str(url or "").strip()
    if not normalized:
        return None
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return _media_meta_dir() / f"{digest}.json"


def record_media_duration(
    url: str,
    duration_seconds: float | None,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
) -> None:
    """Persist a probed duration (and audio shape) against a runtime URL.

    Best effort. The shape is recorded alongside the duration because the audio
    contract's per-request limit is on *decoded* audio: a compressed file can
    sit under the upload limit and still decode past 64 MiB.
    """
    if duration_seconds is None or duration_seconds <= 0:
        return
    meta_path = _meta_path_for_url(url)
    if meta_path is None:
        return

    payload: dict[str, Any] = {
        "url": str(url).strip(),
        "duration_seconds": round(float(duration_seconds), 3),
    }
    decoded = _decoded_audio_bytes(duration_seconds, sample_rate, channels)
    if decoded:
        payload["decoded_audio_bytes"] = decoded
        payload["sample_rate"] = int(sample_rate)
        payload["channels"] = int(channels)

    try:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - metadata write is not worth failing ingest
        logger.warning("[MediaProbe] Failed to record duration for %s: %s", url, exc)
        return

    if len(_DURATION_CACHE) >= _DURATION_CACHE_MAX_ENTRIES:
        _DURATION_CACHE.clear()
    _DURATION_CACHE[str(url).strip()] = float(duration_seconds)


def read_media_metadata(url: str) -> dict[str, Any]:
    """Read the whole sidecar for a runtime URL, or ``{}`` when absent."""
    normalized = str(url or "").strip()
    if not normalized:
        return {}
    meta_path = _meta_path_for_url(normalized)
    if meta_path is None or not meta_path.is_file():
        return {}
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - a bad sidecar just means "unknown"
        logger.warning("[MediaProbe] Unreadable duration sidecar for %s: %s", normalized, exc)
        return {}
    return payload if isinstance(payload, dict) else {}


def read_media_duration(url: str) -> float | None:
    """Look up a previously recorded duration for a runtime URL."""
    normalized = str(url or "").strip()
    if not normalized:
        return None

    cached = _DURATION_CACHE.get(normalized)
    if cached is not None:
        return cached

    meta_path = _meta_path_for_url(normalized)
    if meta_path is None or not meta_path.is_file():
        return None

    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - a bad sidecar just means "unknown"
        logger.warning("[MediaProbe] Unreadable duration sidecar for %s: %s", normalized, exc)
        return None

    value = payload.get("duration_seconds") if isinstance(payload, dict) else None
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    if duration <= 0:
        return None

    if len(_DURATION_CACHE) >= _DURATION_CACHE_MAX_ENTRIES:
        _DURATION_CACHE.clear()
    _DURATION_CACHE[normalized] = duration
    return duration


def probe_and_record_media_duration(
    *,
    url: str | None,
    file_path: str | Path | None,
    mime: str | None,
) -> float | None:
    """Probe a freshly persisted media file and record it against its URL.

    Only audio and video are probed: an image or document has no duration and
    shelling out to ffprobe for them would be pure overhead on every upload.
    """
    normalized_mime = str(mime or "").strip().lower()
    if not (normalized_mime.startswith("audio/") or normalized_mime.startswith("video/")):
        return None
    if not url or file_path is None:
        return None

    probed = _probe_media(file_path)
    if not probed:
        return None

    record_media_duration(
        url,
        probed["duration_seconds"],
        sample_rate=probed["sample_rate"],
        channels=probed["channels"],
    )
    return probed["duration_seconds"]


def attach_duration_to_part(part: dict[str, Any], *, url: str | None = None) -> dict[str, Any]:
    """Add ``duration_seconds`` to a media content part when it is known.

    The token counter reads ``duration_seconds``/``duration_ms``/``duration``
    from the part itself, so this is the handoff point between ingest-time
    measurement and prompt-time accounting.
    """
    if not isinstance(part, dict):
        return part
    if "duration_seconds" in part or "duration_ms" in part:
        return part

    candidate_url = url
    if not candidate_url:
        raw_url = part.get("url")
        if isinstance(raw_url, str):
            candidate_url = raw_url

    duration = read_media_duration(candidate_url) if candidate_url else None
    if duration is None:
        return part

    part["duration_seconds"] = duration
    # Decoded size travels with the part for the same reason duration does: the
    # request-assembly budget check has no file I/O and no ffprobe, so whatever
    # it needs to sum must already be on the part.
    metadata = read_media_metadata(candidate_url) if candidate_url else {}
    decoded = metadata.get("decoded_audio_bytes")
    if isinstance(decoded, int) and decoded > 0:
        part.setdefault("decoded_audio_bytes", decoded)
    # Raw PCM needs ``format.sample_rate`` to match the recording. The probe
    # already measured it at ingest; carrying it here is what lets the wire
    # builder use the real rate instead of the 16 kHz default.
    sample_rate = metadata.get("sample_rate")
    if isinstance(sample_rate, int) and not isinstance(sample_rate, bool) and sample_rate > 0:
        part.setdefault("sample_rate", sample_rate)
    return part


__all__ = [
    "attach_duration_to_part",
    "probe_and_record_media_duration",
    "probe_duration_seconds",
    "read_media_duration",
    "read_media_metadata",
    "record_media_duration",
    "resolve_ffprobe_path",
]
