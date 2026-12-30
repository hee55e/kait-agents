"""Bounded WAV → ALAC candidates for the Codex WS wire copy only."""

from __future__ import annotations

import base64
import binascii
import io
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

WAV_PREFIX = "data:audio/wav;base64,"
_M4A_PREFIX = "data:audio/mp4;base64,"
_MAX_INLINE_BYTES = 50 * 1024 * 1024
_MAX_WORK_BYTES = 64 * 1024 * 1024
_MAX_SOURCES = 4


def _pcm16(data: bytes) -> tuple[int, int, memoryview] | None:
    """Accept one ordinary mono/stereo PCM stream. Reject partial or ambiguous RIFFs."""
    if len(data) < 46 or data[:4] != b"RIFF" or data[8:16] != b"WAVEfmt ":
        return None
    size, fmt, channels, rate, byte_rate, align, depth = struct.unpack_from("<IHHIIHH", data, 16)
    if (int.from_bytes(data[4:8], "little") != len(data) - 8 or size != 16 or fmt != 1
            or channels not in (1, 2) or depth != 16 or not 8000 <= rate <= 48000
            or align != 2 * channels or byte_rate != align * rate):
        return None
    pos = 36
    # FFmpeg commonly emits an INFO list (title, encoder) before the audio.
    # Do not silently discard cues, loops, multiple streams or other metadata.
    if data[pos:pos + 4] == b"LIST":
        length = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + length
        if length > 65536 or end > len(data) or data[pos + 8:pos + 12] != b"INFO":
            return None
        pos += 12
        while pos + 8 <= end:
            if data[pos:pos + 4] not in (b"INAM", b"ISFT"):
                return None
            size = int.from_bytes(data[pos + 4:pos + 8], "little")
            pos += 8 + size + (size & 1)
        if pos != end:
            return None
    if data[pos:pos + 4] != b"data":
        return None
    size = int.from_bytes(data[pos + 4:pos + 8], "little")
    if not size or size % align or pos + 8 + size != len(data) or size > byte_rate * 1200:
        return None
    return channels, rate, memoryview(data)[pos + 8:]


def _encode_verified(binary: str, source: bytes) -> bytes | None:
    pcm = _pcm16(source)
    if pcm is None:
        return None
    channels, rate, samples = pcm
    # Only the seekable, self-generated M4A needs a temporary file. No input
    # paths, URLs, raw user args, shell interpolation or external protocols.
    command = [binary, "-nostdin", "-v", "error", "-xerror", "-max_alloc", "134217728", "-protocol_whitelist", "pipe"]
    with tempfile.TemporaryDirectory(prefix="kait-alac-") as folder:
        target = Path(folder, "audio.m4a")
        subprocess.run(
            [*command, "-f", "wav", "-i", "pipe:0", "-map", "0:a:0", "-c:a", "alac", "-movflags", "+faststart",
             "-f", "ipod", "-fs", str(len(source)), "-n", str(target)],
            input=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=True,
        )
        if not 0 < target.stat().st_size < len(source):
            return None
        encoded = target.read_bytes()
    # Decode without imposing a channel count or sample rate. The WAV pipe
    # has no seekable length, so read one frame beyond the expected end.
    decoded = subprocess.run(
        [*command, "-f", "mov", "-i", "pipe:0", "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"],
        input=encoded, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=True,
    ).stdout
    with wave.open(io.BytesIO(decoded), "rb") as audio:
        if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) != (channels, rate, 2):
            return None
        if audio.readframes(len(samples) // (channels * 2) + 1) != samples:
            return None
    return encoded


def reduce_wav_slots(slots: dict[str, list[dict]], overage: int, receipt: dict[str, int]) -> int:
    """Try the highest-impact source first. Never cache or replace failed candidates."""
    if not slots or overage <= 0:
        return 0
    binary = shutil.which("ffmpeg")
    if not binary:
        return 0
    saved = 0
    remaining = _MAX_WORK_BYTES
    ranked = sorted(slots, key=lambda url: len(url) * len(slots[url]), reverse=True)
    for url in ranked[:_MAX_SOURCES]:
        encoded_length = len(url) - len(WAV_PREFIX)
        if len(url) > _MAX_INLINE_BYTES or encoded_length <= 0 or encoded_length % 4:
            continue
        cost = encoded_length // 4 * 3
        if cost > remaining:
            continue
        remaining -= cost
        try:
            raw = base64.b64decode(url[len(WAV_PREFIX):], validate=True)
            candidate = _encode_verified(binary, raw)
        except (OSError, subprocess.SubprocessError, binascii.Error, wave.Error, EOFError, struct.error):
            # An unavailable encoder must not suppress the normal image ladder.
            receipt["codex_websocket_audio_preparation_errors"] += 1
            continue
        if candidate is None:
            continue
        replacement = _M4A_PREFIX + base64.b64encode(candidate).decode("ascii")
        if len(replacement) >= len(url):
            continue
        for part in slots[url]:
            part["audio_url"] = replacement
        receipt["codex_websocket_lossless_audio_replacements"] += len(slots[url])
        saved += (len(url) - len(replacement)) * len(slots[url])
        if saved >= overage:
            break
    return saved
