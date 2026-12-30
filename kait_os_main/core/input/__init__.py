"""
Input Parser System

OS 레벨 입력 파서 시스템.
모든 입력은 파서를 통해 구조화된 데이터로 변환됩니다.
"""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.content import UniversalContent, ensure_ucf
from kait_os_main.core.common.utils import normalize_attachment_fields

from .base import BaseInputParser, ParsedInput
from .registry import InputParserRegistry, parser_registry

logger = logging.getLogger(__name__)


def get_parser(input_type: str):
    """파서 가져오기"""
    return parser_registry.get(input_type)


def can_handle(input_type: str) -> bool:
    """해당 타입 처리 가능 여부"""
    return parser_registry.can_handle(input_type)


def detect_type(raw_input, attachments=None) -> str:
    """입력 타입 자동 감지"""
    return parser_registry.detect_type(raw_input, attachments)


async def parse(input_type: str, raw_input, attachments=None):
    """입력 파싱 실행"""
    return await parser_registry.parse(input_type, raw_input, attachments)


def _attachment_to_dict(item: Any) -> dict[str, Any] | None:
    normalized = normalize_attachment_fields(item)
    return normalized if normalized else None


def _build_attachment_dedup_key(att: dict[str, Any]) -> tuple[str, str, str]:
    """
    Build a stable identity key for attachment deduplication.

    Priority:
    1) content payload identity (strongest)
    2) URL identity
    3) metadata-only fallback
    """
    filename = str(att.get("filename") or "").strip()
    mime = str(att.get("mime") or att.get("mime_type") or "").strip().lower()
    content_base64 = str(att.get("content_base64") or att.get("data") or "").strip()
    url = str(att.get("url") or "").strip()

    if content_base64:
        return ("content", mime, content_base64)
    if url:
        return ("url", mime, url)
    return ("meta", mime, filename)


def normalize_attachments(attachments: Any) -> list[dict[str, Any]]:
    if not isinstance(attachments, list):
        return []
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in attachments:
        att = _attachment_to_dict(item)
        if att is None:
            continue

        mime = str(att.get("mime") or att.get("mime_type") or "")
        content_base64 = str(att.get("content_base64") or att.get("data") or "")
        key = _build_attachment_dedup_key(att)
        if key in seen:
            continue
        seen.add(key)

        if mime and "mime" not in att:
            att["mime"] = mime
        if content_base64 and "content_base64" not in att:
            att["content_base64"] = content_base64
        normalized.append(att)

    return normalized


def extract_inline_image_attachments(content: UniversalContent) -> list[dict[str, Any]]:
    """UCF 내 inline image(image_url/data URL + inline_data image/*)를 Attachment로 승격."""
    if not isinstance(content, list):
        return []

    extracted: list[dict[str, Any]] = []
    for idx, part in enumerate(content):
        if not isinstance(part, dict):
            continue

        part_type = str(part.get("type") or "")
        if part_type == "inline_data":
            mime = str(part.get("mime_type") or part.get("mime") or "")
            if not mime.startswith("image/"):
                continue
            payload = str(part.get("data") or part.get("content_base64") or "")
            if not payload:
                continue
            ext = mime.split("/", 1)[-1] or "bin"
            extracted.append(
                {
                    "filename": str(part.get("filename") or f"inline_image_{idx}.{ext}"),
                    "mime": mime,
                    "content_base64": payload,
                }
            )
            continue

        if part_type == "image_url":
            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                url = str(image_url.get("url") or "")
            else:
                url = str(part.get("url") or "")
            if not url.startswith("data:image/"):
                continue
            try:
                header, payload = url.split(",", 1)
                mime = header.split(":", 1)[1].split(";", 1)[0]
                ext = mime.split("/", 1)[-1] or "bin"
            except Exception:
                continue
            if not payload:
                continue
            extracted.append(
                {
                    "filename": str(part.get("filename") or f"inline_image_{idx}.{ext}"),
                    "mime": mime,
                    "content_base64": payload,
                }
            )

    return extracted


def merge_promoted_inline_attachments(
    content: UniversalContent,
    attachments: list[Any] | None,
) -> list[dict[str, Any]]:
    merged: list[Any] = []
    if isinstance(attachments, list):
        merged.extend(attachments)
    merged.extend(extract_inline_image_attachments(content))
    return normalize_attachments(merged)


def persist_attachments_with_urls(
    *,
    request_attachments: list[Any],
    attachment_handler: Any,
    attachment_factory,
    log: Any,
) -> list[Any]:
    """Attachment URL 영속화 SSOT 유틸."""
    if not request_attachments:
        return []
    if attachment_handler is None:
        return list(request_attachments)

    persisted_attachments: list[Any] = []
    for att in request_attachments:
        att_dict = _attachment_to_dict(att)
        if att_dict is None:
            persisted_attachments.append(att)
            continue
        normalized_current = normalize_attachments([att_dict])
        if normalized_current:
            att_dict = normalized_current[0]
        try:
            if att_dict.get("url"):
                url = att_dict["url"]
                promote = getattr(attachment_handler, "promote_temporary_runtime_url", None)
                promoted_url = promote(url) if callable(promote) else url
                if promoted_url != url:
                    persisted_attachments.append(
                        attachment_factory(
                            filename=att_dict.get("filename", ""),
                            content_base64=att_dict.get("content_base64", ""),
                            mime=att_dict.get("mime"),
                            url=promoted_url,
                        )
                    )
                else:
                    persisted_attachments.append(att)
                continue

            if att_dict.get("content_base64"):
                persisted = attachment_handler.persist_local(att_dict)
                if persisted.get("url"):
                    persisted_attachments.append(
                        attachment_factory(
                            filename=att_dict.get("filename", ""),
                            content_base64=att_dict.get("content_base64", ""),
                            mime=att_dict.get("mime"),
                            url=persisted["url"],
                        )
                    )
                    log.info("[core.input] 💾 Persisted attachment with URL: %s", persisted["url"])
                else:
                    persisted_attachments.append(att)
            else:
                persisted_attachments.append(att)
        except Exception as exc:
            log.warning("[core.input] Failed to persist attachment: %s", exc)
            persisted_attachments.append(att)

    return persisted_attachments


async def normalize_request_payload(
    raw_input: Any,
    attachments: list[Any] | None = None,
    *,
    input_type: str | None = None,
) -> tuple[str, UniversalContent, list[dict[str, Any]], ParsedInput | None]:
    """Parse + normalize request input into UCF/attachment SSOT.

    Returns:
        (resolved_input_type, normalized_user_message_ucf, normalized_attachments, parsed_input)
    """
    resolved_input_type = str(input_type or "").strip() or detect_type(raw_input, attachments)

    parsed: ParsedInput | None = None
    try:
        parsed = await parse(resolved_input_type, raw_input, attachments)
    except Exception as exc:
        logger.warning(
            "[core.input] Failed to parse input (type=%s); continue with UCF normalization only: %s",
            resolved_input_type,
            exc,
        )
        parsed = None

    normalized_content: UniversalContent = ensure_ucf(raw_input)
    if normalized_content in ("", []) and parsed is not None and getattr(parsed, "text", None):
        normalized_content = ensure_ucf(parsed.text)

    merged_attachments: list[Any] = []
    if isinstance(attachments, list):
        merged_attachments.extend(attachments)
    if parsed is not None and isinstance(getattr(parsed, "attachments", None), list):
        merged_attachments.extend(parsed.attachments)

    normalized_attachments = merge_promoted_inline_attachments(normalized_content, merged_attachments)
    return resolved_input_type, normalized_content, normalized_attachments, parsed


__all__ = [
    "parser_registry",
    "InputParserRegistry",
    "BaseInputParser",
    "ParsedInput",
    "get_parser",
    "can_handle",
    "detect_type",
    "parse",
    "normalize_request_payload",
    "normalize_attachments",
    "extract_inline_image_attachments",
    "merge_promoted_inline_attachments",
    "persist_attachments_with_urls",
]
logger.debug(f"Input Parser System initialized with parsers: {parser_registry.list_types()}")
