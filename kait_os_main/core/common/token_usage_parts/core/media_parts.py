from __future__ import annotations

import mimetypes
from typing import Any
from urllib.parse import unquote, urlsplit


# Built-in tables, not the host registry or global add_type() mutations. This
# shared accounting classifier must agree on every worker/OS. Common types
# (strict=False) include WebP on supported Python versions.
_MEDIA_MIME_TYPES = mimetypes.MimeTypes()


def guess_file_mime_type(part: dict[str, Any]) -> str:
    for candidate in (part.get("mime_type"), part.get("mime"), part.get("content_type")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()

    for candidate in (
        part.get("filename"),
        part.get("file_name"),
        part.get("file_url"),
        part.get("file_uri"),
        part.get("url"),
        part.get("reference"),
    ):
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        reference = candidate.strip()
        try:
            if not reference.startswith("data:"):
                parsed = urlsplit(reference)
                # Keep Windows drive paths intact; strip URL query/fragment and
                # decode the path only, never the encoded content of data URLs.
                if len(parsed.scheme) != 1:
                    reference = unquote(parsed.path)
            guessed, _ = _MEDIA_MIME_TYPES.guess_type(reference, strict=False)
        except ValueError:
            # Malformed metadata is unknown media, not a prompt-budget crash.
            continue
        if guessed:
            return guessed.lower()

    return ""


def count_media_parts(content: Any) -> dict[str, int]:
    counts = {
        "image_parts": 0,
        "video_parts": 0,
        "audio_parts": 0,
    }
    if not isinstance(content, list):
        return counts

    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type", "")).lower()
        if part_type in {"image", "image_url"}:
            counts["image_parts"] += 1
        elif part_type in {"video", "video_url"}:
            counts["video_parts"] += 1
        elif part_type in {"audio", "audio_url"}:
            counts["audio_parts"] += 1
        elif part_type == "inline_data":
            mime_type = str(part.get("mime_type", "")).lower()
            if mime_type.startswith("image/"):
                counts["image_parts"] += 1
            elif mime_type.startswith("video/"):
                counts["video_parts"] += 1
            elif mime_type.startswith("audio/"):
                counts["audio_parts"] += 1
        elif part_type in {"file", "file_url"}:
            mime_type = guess_file_mime_type(part)
            if mime_type.startswith("image/"):
                counts["image_parts"] += 1
            elif mime_type.startswith("video/"):
                counts["video_parts"] += 1
            elif mime_type.startswith("audio/"):
                counts["audio_parts"] += 1
    return counts


__all__ = ["count_media_parts", "guess_file_mime_type"]
