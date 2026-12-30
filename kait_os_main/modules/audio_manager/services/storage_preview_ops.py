from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

_ALLOWED_OUTPUT_FORMATS = {
    "png": ("png", "image/png"),
    "webp": ("webp", "image/webp"),
    "jpeg": ("mjpeg", "image/jpeg"),
    "jpg": ("mjpeg", "image/jpeg"),
}


class AudioCoverNotFoundError(RuntimeError):
    """Raised when an audio asset has no embedded cover-art stream."""


def _resolve_output_format(output_format: str) -> tuple[str, str, str]:
    normalized = str(output_format or "png").strip().lower()
    codec, mime = _ALLOWED_OUTPUT_FORMATS.get(normalized, _ALLOWED_OUTPUT_FORMATS["png"])
    canonical = "jpeg" if normalized in {"jpg", "jpeg"} else normalized if normalized in _ALLOWED_OUTPUT_FORMATS else "png"
    return canonical, codec, mime


def _require_binary(binary_name: str) -> str:
    binary_path = shutil.which(binary_name)
    if not binary_path:
        raise RuntimeError(f"{binary_name} binary is not available")
    return binary_path


async def _run_bytes_command(*args: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0 or not stdout:
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else "unknown command error"
        raise RuntimeError(stderr_text)
    return bytes(stdout)


async def _probe_cover_stream_available(audio_path: str | Path) -> bool:
    ffprobe_path = _require_binary("ffprobe")
    process = await asyncio.create_subprocess_exec(
        ffprobe_path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        str(audio_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else "unknown ffprobe error"
        raise RuntimeError(f"ffprobe cover probe failed: {stderr_text}")

    payload = json.loads(stdout.decode("utf-8", errors="replace") or "{}")
    streams = payload.get("streams") or []
    for stream in streams:
        if str(stream.get("codec_type") or "").lower() != "video":
            continue
        disposition = stream.get("disposition") or {}
        if disposition.get("attached_pic") == 1:
            return True
        tags = stream.get("tags") or {}
        comment = " ".join(str(tags.get(key) or "") for key in ("comment", "title")).lower()
        if "cover" in comment or "album art" in comment:
            return True
    return False


async def build_audio_waveform_bytes(
    audio_path: str | Path,
    *,
    max_width: int = 1024,
    height: int = 256,
    output_format: str = "png",
) -> tuple[bytes, str]:
    ffmpeg_path = _require_binary("ffmpeg")

    resolved_width = max(64, min(int(max_width), 4096))
    resolved_height = max(32, min(int(height), 1024))
    _, codec_name, mime_type = _resolve_output_format(output_format)
    filter_expr = (
        f"aformat=channel_layouts=mono,"
        f"showwavespic=s={resolved_width}x{resolved_height}:colors=white"
    )

    stdout = await _run_bytes_command(
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(audio_path),
        "-filter_complex",
        filter_expr,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        codec_name,
        "pipe:1",
    )
    return stdout, mime_type


async def build_audio_cover_bytes(
    audio_path: str | Path,
    *,
    max_edge: int = 1024,
    output_format: str = "png",
) -> tuple[bytes, str]:
    ffmpeg_path = _require_binary("ffmpeg")
    has_cover = await _probe_cover_stream_available(audio_path)
    if not has_cover:
        raise AudioCoverNotFoundError("embedded audio cover art not found")

    resolved_edge = max(64, min(int(max_edge), 2048))
    _, codec_name, mime_type = _resolve_output_format(output_format)
    scale_filter = (
        f"scale=w='min({resolved_edge},iw)':"
        f"h='min({resolved_edge},ih)':"
        "force_original_aspect_ratio=decrease:flags=lanczos"
    )

    try:
        stdout = await _run_bytes_command(
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-vf",
            scale_filter,
            "-f",
            "image2pipe",
            "-vcodec",
            codec_name,
            "pipe:1",
        )
    except RuntimeError as exc:
        stderr_text = str(exc).lower()
        if "matches no streams" in stderr_text or "stream map" in stderr_text:
            raise AudioCoverNotFoundError("embedded audio cover art not found") from exc
        raise RuntimeError(f"ffmpeg cover extraction failed: {exc}") from exc

    return stdout, mime_type


__all__ = [
    "AudioCoverNotFoundError",
    "build_audio_cover_bytes",
    "build_audio_waveform_bytes",
]
