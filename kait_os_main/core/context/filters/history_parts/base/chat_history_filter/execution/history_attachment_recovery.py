"""Fail-closed replay of an uploaded original for a provable legacy JPEG."""
from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.common.handlers.multimodal_parts.core.support import MAX_FILE_SIZE_MB
from kait_os_main.core.common.handlers.multimodal_parts.execution.image import (
    ImageNormalizationError,
    optimize_image_for_model,
    prepare_base64_image_for_provider,
)
from kait_os_main.core.config import Config

_MAX_BYTES = int(MAX_FILE_SIZE_MB * 1024 * 1024)
_LEGACY_PREFIX = "data:image/jpeg;base64,"
_UPLOAD_NAME = re.compile(r"[0-9a-f]{32}-[^/\\:%?#\x00-\x1f]+")


def _original_attachment(row: dict[str, Any], owner: str) -> tuple[str, str, str, int | None] | None:
    metadata = row.get("message_metadata")
    attachments = metadata.get("attachments") if isinstance(metadata, dict) else None
    if not isinstance(attachments, list):
        return None
    prefix = f"/files/attachments/{owner}/"
    candidates: set[tuple[str, str, str, int | None]] = set()
    for item in attachments:
        if not isinstance(item, dict) or item.get("type") != "image":
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(prefix):
            continue
        name = url[len(prefix):]
        if not _UPLOAD_NAME.fullmatch(name) or name[33:] != item.get("filename") or name.endswith((" ", ".")):
            continue
        mime = str(item.get("mime") or item.get("mime_type") or "").partition(";")[0].strip().lower()
        if mime == "image/jpg":
            mime = "image/jpeg"
        size = item.get("size")
        candidates.add((url, name, mime, size if type(size) is int else None))
    # Never choose between possible originals, scan for siblings, or trust an
    # inline part's source_url or an [Image Source: ...] presentation string.
    return next(iter(candidates)) if len(candidates) == 1 else None


def _verified_original(
    owner: str, name: str, legacy_url: str, expected_mime: str, expected_size: int | None,
) -> tuple[str, str] | None:
    try:
        root = Path(Config.ATTACHMENTS_DIR).resolve(strict=True)
        path = root / owner / name
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > _MAX_BYTES:
            return None
        with path.open("rb") as handle:
            raw = handle.read(_MAX_BYTES + 1)
        if not raw or len(raw) > _MAX_BYTES or (expected_size is not None and len(raw) != expected_size):
            return None
        payload = base64.b64encode(raw).decode("ascii")
        verified_payload, mime = prepare_base64_image_for_provider(payload, preserve_supported_dimensions=True)
        if mime != expected_mime or verified_payload != payload or legacy_url == f"data:{mime};base64,{payload}":
            return None
        # The original candidate must reproduce the exact old producer bytes.
        # A later edit/re-encode or an encoder difference is a safe non-match.
        derivative, _ = optimize_image_for_model(raw)
        if legacy_url != _LEGACY_PREFIX + base64.b64encode(derivative).decode("ascii"):
            return None
        return f"data:{mime};base64,{payload}", mime
    except (OSError, RuntimeError, ImageNormalizationError):
        return None


async def restore_legacy_user_attachment_images(
    messages: list[dict[str, Any]], durable_rows: list[dict[str, Any]], user_id: UUID | None,
) -> None:
    """Repair detached history before its configured age/count policy runs."""
    if not isinstance(user_id, UUID):
        return
    owner = str(user_id)
    rows_by_id = {
        row["message_id"]: row for row in durable_rows
        if row.get("message_id") and row.get("sender_type") == "user" and row.get("sender_id") == owner
    }
    for message in messages:
        if message.get("role") != "user" or not isinstance(message.get("content"), list):
            continue
        row = rows_by_id.get(message.get("message_id"))
        if row is None or not (source := _original_attachment(row, owner)):
            continue
        source_url, name, expected_mime, expected_size = source
        if not expected_mime:
            continue
        # One candidate and one legacy image only. Keep available reference
        # images, new PNGs and prior low-detail projections as they are.
        images = [part for part in message["content"] if isinstance(part, dict) and part.get("type") == "image_url"]
        if len(images) != 1 or not isinstance(image := images[0].get("image_url"), dict):
            continue
        legacy_url = image.get("url")
        if image.get("detail") == "low" or not isinstance(legacy_url, str) or not legacy_url.startswith(_LEGACY_PREFIX):
            continue
        if len(legacy_url) > len(_LEGACY_PREFIX) + 4 * ((_MAX_BYTES + 2) // 3):
            continue
        verified = await asyncio.to_thread(_verified_original, owner, name, legacy_url, expected_mime, expected_size)
        if verified is not None:
            url, mime = verified
            # Replace the projected part; do not mutate the durable row's nested dict.
            index = message["content"].index(images[0])
            message["content"][index] = {
                **images[0], "image_url": {**image, "url": url, "mime_type": mime, "source_url": source_url},
            }
