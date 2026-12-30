"""Bounded, provider-independent video evidence from already authorized bytes."""

# quality-gate: allow-any because=media input and decoder output are heterogeneous JSON records
from __future__ import annotations

import base64
import io
import json
import math
import shutil
import subprocess
import tempfile
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from typing import Any

MAX_VIDEO_INPUT_BYTES = 100 * 1024 * 1024
# One video_read window. The model is told these numbers in the question prompt, so
# the prompt and the decoder read them from here instead of repeating literals.
MAX_VIDEO_WINDOW_SECONDS = 30
MAX_VIDEO_FRAMES = 64
# Replayed from stored assets selections, newest first. Byte-only compaction
# protects the same set even when several selections share a single URL.
MAX_REPLAY_VIDEO_SELECTIONS = 4
_MAX_OUTPUT = 32 * 1024 * 1024
_SAMPLE_RATE = 16000


class VideoReadError(ValueError):
    """Only safe, actionable diagnostics may leave this module."""


def _run(name: str, args: list[str], timeout: int = 60) -> bytes:
    binary = shutil.which(name)
    if not binary:
        raise VideoReadError("FFmpeg and FFprobe are required for local video reads.")
    try:
        # Never expose the decoder log or local temp path in model-facing errors.
        return subprocess.run(
            [binary, "-v", "error", "-max_alloc", "134217728", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise VideoReadError("Video decode failed. Try a smaller range or another MP4/WebM file.") from exc


@contextmanager
def _source(data: bytes) -> Iterator[list[str]]:
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_VIDEO_INPUT_BYTES:
        raise VideoReadError("Provide a nonempty video up to 100 MiB.")
    # No playlist probing, external data references, URL fetches or nested demuxers.
    if data.startswith(b"\x1aE\xdf\xa3"):
        demuxer = ["-f", "matroska"]
    elif data[4:8] in (b"ftyp", b"moov", b"wide", b"mdat", b"free"):
        demuxer = ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
    else:
        raise VideoReadError("Use MP4/MOV or WebM/MKV video.")
    try:
        # Normal MP4s may put moov after mdat; a non-seekable pipe loses those frames.
        with tempfile.TemporaryDirectory(prefix="kait-video-") as directory:
            path = Path(directory) / "clip.bin"
            path.write_bytes(data)
            yield ["-protocol_whitelist", "file", "-threads", "1", "-max_pixels", "33554432", *demuxer, "-i", str(path)]
    except OSError as exc:
        raise VideoReadError("Local video storage unavailable.") from exc


def _probe(source: list[str]) -> dict[str, Any]:
    fields = (
        "format=duration:stream=codec_type,width,height,avg_frame_rate,r_frame_rate,duration:stream_side_data=rotation"
    )
    raw = _run("ffprobe", ["-of", "json", "-show_entries", fields, *source], timeout=20)
    try:
        parsed = json.loads(raw)
        streams = parsed["streams"]
        video = next(s for s in streams if s.get("codec_type") == "video")
        duration = float(video.get("duration") or parsed["format"]["duration"])
        w, h = int(video["width"]), int(video["height"])
        if any(int(side.get("rotation", 0)) % 180 == 90 for side in video.get("side_data_list", [])):
            w, h = h, w  # ffmpeg autorotation precedes display-space crop.
        avg = video.get("avg_frame_rate")
        fps = float(Fraction(avg if avg and avg != "0/0" else video["r_frame_rate"]))
        if not (0 < duration <= 86400 and 0 < fps <= 480 and 0 < w <= 8192 and 0 < h <= 8192 and w * h <= 33554432):
            raise ValueError
    except (KeyError, StopIteration, TypeError, ValueError, ZeroDivisionError, OverflowError) as exc:
        raise VideoReadError("Missing or unsupported video duration, dimensions or frame rate.") from exc
    return {
        "duration_seconds": duration,
        "width": w,
        "height": h,
        "source_fps": fps,
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def video_metadata(data: bytes) -> dict[str, Any]:
    with _source(data) as source:
        return _probe(source)


def _number(value: Any, limit: float) -> float:
    if type(value) not in (int, float) or not 0 <= value <= limit:
        raise VideoReadError("Invalid video time or frame rate.")
    return float(value)


def _rectangle(value: Any, *, offsets: bool) -> tuple[int, int, int, int]:
    fields = ("width", "height", "x", "y") if offsets else ("width", "height")
    if not isinstance(value, dict) or any(type(value.get(k)) is not int for k in fields):
        raise VideoReadError("Use integer pixel dimensions and crop offsets.")
    w, h = value["width"], value["height"]
    x, y = (value["x"], value["y"]) if offsets else (0, 0)
    if min(w, h) <= 0 or min(x, y) < 0:
        raise VideoReadError("Invalid video crop or resize dimensions.")
    return w, h, x, y


def _frames(source: list[str], info: dict[str, Any], opts: Any, start: float, end: float) -> list[dict[str, Any]]:
    if not isinstance(opts, dict) or (fps := _number(opts.get("fps"), 60)) < 0.01:
        raise VideoReadError("Specify a sampling rate from 0.01 to 60 fps.")
    count = max(1, math.ceil((end - start) * fps - 1e-9))
    w, h = info["width"], info["height"]
    # A short preroll preserves the frame displayed at a non-grid start. round=up
    # avoids the default half-period look-ahead (e.g. 0.95s just before a cut).
    seek = max(0.0, start - 0.5)
    filters = [f"setpts=PTS-{start - seek:.9f}/TB", f"fps={fps}:start_time=0:round=up:eof_action=pass"]
    if opts.get("crop") is not None:
        cw, ch, x, y = _rectangle(opts["crop"], offsets=True)
        if x + cw > w or y + ch > h:
            raise VideoReadError("Crop exceeds the source frame.")
        filters.append(f"crop={cw}:{ch}:{x}:{y}:exact=1")
        w, h = cw, ch
    if opts.get("size") is not None:
        w, h, _, _ = _rectangle(opts["size"], offsets=False)
        if max(w, h) <= 4096:
            filters.append(f"scale={w}:{h}:flags=lanczos")
    if count > MAX_VIDEO_FRAMES or max(w, h) > 4096 or w * h > 8388608 or count * w * h > 64000000:
        raise VideoReadError("Too many frames or pixels. Reduce the time range, fps or output size.")
    blob = _run(
        "ffmpeg",
        [
            "-nostdin",
            "-filter_threads",
            "1",
            "-ss",
            f"{seek:.9f}",
            "-t",
            f"{end - seek:.9f}",
            *source,
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            ",".join(filters),
            "-frames:v",
            str(count),
            "-c:v",
            "mjpeg",
            "-threads",
            "1",
            "-pix_fmt",
            "yuvj444p",
            "-q:v",
            "3",
            "-fs",
            str(_MAX_OUTPUT),
            "-f",
            "image2pipe",
            "pipe:1",
        ],
    )
    if len(blob) > _MAX_OUTPUT or not blob.endswith(b"\xff\xd9"):
        raise VideoReadError("Frames unavailable or over budget. Request a smaller window.")
    images = blob.split(b"\xff\xd9")[:-1]
    if len(images) != count or not all(image.startswith(b"\xff\xd8") for image in images):
        raise VideoReadError("Incomplete frame selection. Try a shorter window.")
    return [
        {
            "timestamp_seconds": start + i / fps,
            "image_url": "data:image/jpeg;base64," + base64.b64encode(image + b"\xff\xd9").decode("ascii"),
        }
        for i, image in enumerate(images)
    ]


def _audio(source: list[str], start: float, end: float) -> dict[str, Any]:
    if end - start < 0.0125 - 1e-9:
        raise VideoReadError("Request at least 12.5 milliseconds of audio.")
    pcm = _run(
        "ffmpeg",
        [
            "-nostdin",
            "-ss",
            f"{start:.9f}",
            *source,
            "-t",
            f"{end - start:.9f}",
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            str(_SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            "-fs",
            str(60 * _SAMPLE_RATE),
            "-f",
            "s16le",
            "pipe:1",
        ],
    )
    if len(pcm) < 400 or len(pcm) % 2:
        raise VideoReadError("Audio unavailable in this interval. Try frames only.")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setparams((1, 2, _SAMPLE_RATE, 0, "NONE", "NONE"))
        writer.writeframes(pcm)
    return {
        "start_seconds": start,
        "audio_url": "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
    }


def video_window_modalities(request: object) -> tuple[str, ...]:
    """Decode the stored selection, not the caller-facing mode shorthand."""
    modes = request.get("modalities") if isinstance(request, dict) else None
    if (
        not isinstance(modes, list)
        or not 1 <= len(modes) <= 2
        or any(m not in ("frames", "audio") for m in modes)
        or len(set(modes)) != len(modes)
    ):
        return ()
    return tuple(modes)


def read_video(data: bytes, request: dict[str, Any]) -> dict[str, Any]:
    """Decode exactly the requested modalities; do not substitute a different sample count."""
    modes = video_window_modalities(request)
    if not modes:
        raise VideoReadError("Request frames, audio or both.")
    start, end = (_number(request.get(k), 1e9) for k in ("start_seconds", "end_seconds"))
    with _source(data) as source:
        info = _probe(source)
        end = min(end, info["duration_seconds"])
        if not 0 < end - start <= MAX_VIDEO_WINDOW_SECONDS:
            raise VideoReadError(f"Choose up to {MAX_VIDEO_WINDOW_SECONDS} seconds inside the video.")
        result = {}
        if "frames" in modes:
            result["frames"] = _frames(source, info, request.get("frames"), start, end)
        if "audio" in modes and info["has_audio"]:
            result["audio"] = _audio(source, start, end)
        if not result:
            raise VideoReadError("This video has no audio track.")
        return result
