"""Conversation preflight attachment helpers."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.input import extract_inline_image_attachments as extract_inline_image_attachments_ssot
from kait_os_main.core.input import normalize_attachments as normalize_attachments_ssot
from kait_os_main.core.input import persist_attachments_with_urls as persist_attachments_with_urls_ssot


class _NoopLogger:
    @staticmethod
    def info(*_args, **_kwargs) -> None:
        return None

    @staticmethod
    def warning(*_args, **_kwargs) -> None:
        return None


def extract_images_from_ucf(content: Any) -> list[dict[str, Any]]:
    """Extract inline images from normalized UCF content."""
    extracted = extract_inline_image_attachments_ssot(content)
    canonical: list[dict[str, Any]] = []
    for idx, item in enumerate(extracted):
        normalized = normalize_attachments_ssot([item])
        if not normalized:
            continue
        image = normalized[0]
        payload = str(image.get("content_base64") or "").strip()
        if not payload:
            continue
        mime = str(image.get("mime") or image.get("mime_type") or "").strip()
        if not mime:
            continue
        ext = mime.split("/", 1)[-1] or "bin"
        filename = str(image.get("filename") or f"inline_image_{idx}.{ext}")
        canonical.append(
            {
                "filename": filename,
                "content_base64": payload,
                "mime": mime,
            }
        )
    return canonical


async def persist_images_with_urls(
    images: list[dict[str, Any]],
    attachment_handler: Any,
) -> list[dict[str, Any]]:
    """Persist inline images and attach URL when persistence succeeds."""
    if not images:
        return []
    if attachment_handler is None:
        return list(images)

    persisted = persist_attachments_with_urls_ssot(
        request_attachments=images,
        attachment_handler=attachment_handler,
        attachment_factory=lambda **kwargs: dict(kwargs),
        log=_NoopLogger(),
    )
    return [item for item in persisted if isinstance(item, dict)]


def persist_request_attachments_with_urls(
    *,
    request_attachments: list[Any],
    attachment_handler: Any,
    attachment_factory,
    log: Any,
) -> list[Any]:
    """Persist request attachments and preserve fallback behavior on failure."""
    return persist_attachments_with_urls_ssot(
        request_attachments=request_attachments,
        attachment_handler=attachment_handler,
        attachment_factory=attachment_factory,
        log=log,
    )


def promote_temporary_runtime_image_refs(
    *,
    normalized_user_message: Any,
    attachment_handler: Any,
    log: Any,
) -> Any:
    if attachment_handler is None or not isinstance(normalized_user_message, list):
        return normalized_user_message

    promoted_parts: list[Any] = []
    changed = False
    promoted_count = 0

    for part in normalized_user_message:
        if not isinstance(part, dict) or str(part.get("type") or "") != "image_url":
            promoted_parts.append(part)
            continue

        nested = part.get("image_url") if isinstance(part.get("image_url"), dict) else {}
        url = str(nested.get("url") or part.get("url") or "").strip()
        if not url:
            promoted_parts.append(part)
            continue

        promoted_url = attachment_handler.promote_temporary_runtime_url(url)
        if promoted_url == url:
            promoted_parts.append(part)
            continue

        next_part = dict(part)
        next_image_url = dict(nested)
        next_image_url["url"] = promoted_url
        next_part["image_url"] = next_image_url
        promoted_parts.append(next_part)
        changed = True
        promoted_count += 1

    if changed and hasattr(log, "info"):
        try:
            log.info("[ConversationService] Promoted %d temporary runtime image references", promoted_count)
        except Exception:
            pass
    return promoted_parts if changed else normalized_user_message


async def merge_inline_images_into_request_attachments(
    *,
    normalized_user_message: Any,
    request_attachments: list[Any],
    attachment_handler: Any,
    attachment_factory,
    log: Any,
) -> list[Any] | None:
    """Merge inline images promoted from UCF into request attachments."""
    extracted_images = extract_images_from_ucf(normalized_user_message)
    if not extracted_images:
        return None

    persisted_images = await persist_images_with_urls(extracted_images, attachment_handler)
    merged: list[Any] = list(request_attachments or [])
    for image in persisted_images:
        normalized = normalize_attachments_ssot([image])
        if not normalized:
            continue
        item = normalized[0]
        merged.append(
            attachment_factory(
                filename=item.get("filename", ""),
                content_base64=item.get("content_base64", ""),
                mime=item.get("mime"),
                url=item.get("url"),
            )
        )

    if hasattr(log, "info"):
        try:
            log.info("[ConversationService] 🔗 Promoted %d inline images into attachments", len(persisted_images))
        except Exception:
            pass
    return merged


__all__ = [
    "extract_images_from_ucf",
    "persist_images_with_urls",
    "persist_request_attachments_with_urls",
    "promote_temporary_runtime_image_refs",
    "merge_inline_images_into_request_attachments",
]
