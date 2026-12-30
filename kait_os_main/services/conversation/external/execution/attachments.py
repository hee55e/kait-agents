"""Attachment normalization/extraction helpers for messenger bridge."""

from __future__ import annotations

import re
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text, to_content_parts
from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.core.input import normalize_attachments as normalize_attachments_ssot

_MARKDOWN_MEDIA_PATTERN = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")


def normalize_request_attachments(raw_attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize inbound connector attachments into ConversationTurnRequest shape.

    Field coercion/deduplication is delegated to core.input SSOT.
    """
    if not raw_attachments:
        return []

    normalized: list[dict[str, Any]] = []
    normalized_source = normalize_attachments_ssot(raw_attachments)
    for index, normalized_item in enumerate(normalized_source):

        raw_content = normalized_item.get("content_base64")
        if not isinstance(raw_content, str):
            continue
        content_base64 = raw_content.strip()
        if not content_base64:
            continue
        data_url_mime, payload = parse_base64_data_url(content_base64)
        if payload:
            content_base64 = payload.strip()
            if not content_base64:
                continue

        raw_filename = normalized_item.get("filename")
        filename = str(raw_filename).strip() if isinstance(raw_filename, str) and raw_filename.strip() else ""
        if not filename:
            filename = f"attachment_{index + 1}"

        mime = (
            normalized_item.get("mime")
            or normalized_item.get("mime_type")
            or normalized_item.get("content_type")
            or data_url_mime
        )
        if not isinstance(mime, str) or not mime.strip():
            mime = "application/octet-stream"

        outbound: dict[str, Any] = {
            "filename": filename,
            "content_base64": content_base64,
            "mime": mime.strip() if isinstance(mime, str) else "application/octet-stream",
        }
        raw_url = (
            normalized_item.get("url")
            or normalized_item.get("file_url")
            or normalized_item.get("reference")
            or normalized_item.get("original_url")
        )
        if isinstance(raw_url, str) and raw_url.strip():
            outbound["url"] = raw_url.strip()

        normalized.append(outbound)

    return normalized


def extend_unique_attachments(target: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> None:
    """Append new attachments while deduping by (type, url, file_id)."""
    if not incoming:
        return

    seen = {
        (
            str(item.get("type") or ""),
            str(item.get("url") or ""),
            str(item.get("file_id") or ""),
        )
        for item in target
        if isinstance(item, dict)
    }
    for candidate in incoming:
        if not isinstance(candidate, dict):
            continue
        key = (
            str(candidate.get("type") or ""),
            str(candidate.get("url") or ""),
            str(candidate.get("file_id") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        target.append(candidate)


def extract_attachments_from_event_data(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized attachments from streamed tool/AI event payload."""
    attachments: list[dict[str, Any]] = []

    direct = _normalize_attachment(data)
    if direct:
        attachments.append(direct)

    raw_attachments = data.get("attachments")
    if isinstance(raw_attachments, list):
        for item in raw_attachments:
            normalized = _normalize_attachment(item)
            if normalized:
                attachments.append(normalized)

    saved_images = data.get("saved_images")
    if isinstance(saved_images, list):
        for item in saved_images:
            if not isinstance(item, dict):
                continue
            image_id = item.get("image_id")
            url = f"/api/v1/image-search/assets/{image_id}" if image_id else item.get("original_url")
            normalized = _normalize_attachment({"type": "image", "url": url, "caption": item.get("prompt")})
            if normalized:
                attachments.append(normalized)

    saved_videos = data.get("saved_videos")
    if isinstance(saved_videos, list):
        for item in saved_videos:
            if not isinstance(item, dict):
                continue
            video_id = item.get("video_id")
            url = f"/api/v1/video-search/assets/{video_id}" if video_id else item.get("original_url")
            normalized = _normalize_attachment({"type": "video", "url": url, "caption": item.get("prompt")})
            if normalized:
                attachments.append(normalized)

    saved_audios = data.get("saved_audios")
    if isinstance(saved_audios, list):
        for item in saved_audios:
            if not isinstance(item, dict):
                continue
            audio_id = item.get("audio_id")
            url = f"/api/v1/audio-search/assets/{audio_id}" if audio_id else item.get("original_url")
            normalized = _normalize_attachment({"type": "audio", "url": url, "caption": item.get("prompt")})
            if normalized:
                attachments.append(normalized)

    result_payload = data.get("result")
    if result_payload not in (None, ""):
        attachments.extend(extract_attachments_from_content(result_payload))

    return attachments


def extract_attachments_from_content(content: Any) -> list[dict[str, Any]]:
    """Extract normalized attachments from UCF/multimodal content."""
    normalized_content = ensure_ucf(content)
    parts = to_content_parts(normalized_content)
    attachments: list[dict[str, Any]] = []

    for part in parts:
        if not isinstance(part, dict):
            continue
        candidate = _content_part_to_candidate(part)
        normalized = _normalize_attachment(candidate)
        if normalized:
            attachments.append(normalized)

    text_only = extract_text(normalized_content)
    if text_only:
        attachments.extend(extract_attachments_from_markdown(text_only))

    return attachments


def extract_attachments_from_markdown(text: str) -> list[dict[str, Any]]:
    """Extract media markdown links as normalized attachment records."""
    if not isinstance(text, str) or not text:
        return []

    attachments: list[dict[str, Any]] = []
    for match in _MARKDOWN_MEDIA_PATTERN.finditer(text):
        media_url = (match.group(1) or "").strip()
        if not media_url:
            continue
        inferred_type = _infer_type_from_url(media_url)
        normalized = _normalize_attachment({"type": inferred_type, "url": media_url})
        if normalized:
            attachments.append(normalized)
    return attachments


def _content_part_to_candidate(part: dict[str, Any]) -> dict[str, Any]:
    part_type = str(part.get("type") or "").strip().lower()
    candidate: dict[str, Any]

    if part_type == "image_url":
        image_url = part.get("image_url")
        candidate = {"type": "image", "url": image_url.get("url")} if isinstance(image_url, dict) else {}
    elif part_type in ("video", "video_url"):
        candidate = {"type": "video", "url": part.get("video_url") or part.get("url")}
    elif part_type in ("audio", "audio_url"):
        candidate = {"type": "audio", "url": part.get("audio_url") or part.get("url")}
    elif part_type in ("file", "file_url", "attachment"):
        candidate = {"type": "file", "url": part.get("file_url") or part.get("url") or part.get("reference")}
    else:
        candidate = {"type": part.get("type"), "url": part.get("url"), "file_id": part.get("file_id")}

    if isinstance(part.get("filename"), str) and part.get("filename"):
        candidate["filename"] = part.get("filename")
    if isinstance(part.get("mime_type"), str) and part.get("mime_type"):
        candidate["mime_type"] = part.get("mime_type")
    return candidate


def _infer_type_from_url(url: str) -> str:
    lowered = url.lower()
    if "/audio-search/assets/" in lowered:
        return "audio"
    if "/video-search/assets/" in lowered:
        return "video"
    if "/image-search/assets/" in lowered:
        return "image"
    if lowered.endswith((".mp4", ".webm", ".mov", ".avi", ".mkv")):
        return "video"
    if lowered.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")):
        return "image"
    if lowered.endswith((".mp3", ".wav", ".ogg", ".m4a")):
        return "audio"
    return "file"


def _normalize_attachment(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None

    url: str | None = None
    file_id = raw.get("file_id")
    explicit_type = raw.get("type")
    mime_type = raw.get("mime_type") or raw.get("mime")

    if isinstance(raw.get("image_url"), dict):
        maybe_url = raw.get("image_url", {}).get("url")
        if isinstance(maybe_url, str) and maybe_url:
            url = maybe_url

    if not url:
        for key in ("url", "file_url", "reference", "original_url", "video_url", "audio_url"):
            value = raw.get(key)
            if isinstance(value, str) and value:
                url = value
                break

    if not url and not (isinstance(file_id, str) and file_id):
        return None

    normalized_type = "file"
    if isinstance(explicit_type, str) and explicit_type.strip():
        lowered = explicit_type.strip().lower()
        aliases = {
            "image_url": "image",
            "video_url": "video",
            "audio_url": "audio",
            "file_url": "file",
        }
        normalized_type = aliases.get(lowered, lowered)
    elif isinstance(mime_type, str) and mime_type:
        mime_lower = mime_type.lower()
        if mime_lower.startswith("image/"):
            normalized_type = "image"
        elif mime_lower.startswith("video/"):
            normalized_type = "video"
        elif mime_lower.startswith("audio/"):
            normalized_type = "audio"
    elif isinstance(url, str) and url:
        normalized_type = _infer_type_from_url(url)

    normalized: dict[str, Any] = {"type": normalized_type}
    if isinstance(url, str) and url:
        normalized["url"] = url
    if isinstance(file_id, str) and file_id:
        normalized["file_id"] = file_id
    if isinstance(raw.get("filename"), str) and raw.get("filename"):
        normalized["filename"] = raw.get("filename")
    if isinstance(raw.get("caption"), str) and raw.get("caption"):
        normalized["caption"] = raw.get("caption")
    elif isinstance(raw.get("prompt"), str) and raw.get("prompt"):
        normalized["caption"] = raw.get("prompt")
    if isinstance(mime_type, str) and mime_type:
        normalized["mime_type"] = mime_type
    return normalized


__all__ = [
    "normalize_request_attachments",
    "extend_unique_attachments",
    "extract_attachments_from_event_data",
    "extract_attachments_from_content",
    "extract_attachments_from_markdown",
]
