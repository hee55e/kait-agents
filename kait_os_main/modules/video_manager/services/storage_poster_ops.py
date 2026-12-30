from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

_POSTER_FRAME_TIME_SECONDS = 0.5
_ALLOWED_OUTPUT_FORMATS = {
    "webp": ("webp", "image/webp"),
    "jpeg": ("mjpeg", "image/jpeg"),
    "jpg": ("mjpeg", "image/jpeg"),
    "png": ("png", "image/png"),
}


def _resolve_output_format(output_format: str) -> tuple[str, str, str]:
    normalized = str(output_format or "webp").strip().lower()
    codec, mime = _ALLOWED_OUTPUT_FORMATS.get(normalized, _ALLOWED_OUTPUT_FORMATS["webp"])
    canonical = "jpeg" if normalized in {"jpg", "jpeg"} else normalized if normalized in _ALLOWED_OUTPUT_FORMATS else "webp"
    return canonical, codec, mime


async def build_video_poster_bytes(
    video_path: str | Path,
    *,
    max_edge: int = 512,
    output_format: str = "webp",
) -> tuple[bytes, str]:
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        raise RuntimeError("ffmpeg binary is not available")

    resolved_max_edge = max(32, min(int(max_edge), 2048))
    canonical_format, codec_name, mime_type = _resolve_output_format(output_format)
    scale_filter = (
        f"scale=w='min({resolved_max_edge},iw)':"
        f"h='min({resolved_max_edge},ih)':"
        "force_original_aspect_ratio=decrease:flags=lanczos"
    )

    process = await asyncio.create_subprocess_exec(
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        str(_POSTER_FRAME_TIME_SECONDS),
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        scale_filter,
        "-f",
        "image2pipe",
        "-vcodec",
        codec_name,
        "pipe:1",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0 or not stdout:
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else "unknown ffmpeg error"
        raise RuntimeError(f"ffmpeg poster extraction failed: {stderr_text}")

    return bytes(stdout), mime_type


__all__ = ["build_video_poster_bytes"]
