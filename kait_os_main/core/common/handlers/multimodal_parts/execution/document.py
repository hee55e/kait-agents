import asyncio
import base64
import logging
from typing import Any

from kait_os_main.core.common.attachment_parsing_policy import (
    apply_attachment_text_limit,
    extract_url_hint_from_base64,
    extract_url_hint_from_text,
    is_url_hint_candidate,
    should_parse_attachment,
)
from kait_os_main.core.common.utils import get_attachment_content, get_attachment_mime_type

from ..core.support import PARSER_AVAILABLE, UniversalFileParser

logger = logging.getLogger(__name__)


def _to_attachment_dict(attachment: Any) -> dict[str, Any]:
    if isinstance(attachment, dict):
        return attachment
    if hasattr(attachment, "model_dump"):
        try:
            return attachment.model_dump()
        except Exception:
            return {}
    try:
        return dict(attachment)
    except Exception:
        return {}


def _decode_content(content_base64: str) -> bytes:
    payload = content_base64
    if payload.startswith("data:"):
        payload = payload.split(",", 1)[1]
    return base64.b64decode(payload)


def _parse_single_document(
    attachment: Any,
    *,
    persist_attachments: bool,
    custom_settings: dict[str, Any] | None,
) -> tuple[str, str] | None:
    data = _to_attachment_dict(attachment)
    filename = data.get("filename", "")
    mime = get_attachment_mime_type(data, default="")
    content_base64 = get_attachment_content(data)
    url_hint = extract_url_hint_from_text(data.get("url")) if isinstance(data.get("url"), str) else None
    if not url_hint and is_url_hint_candidate(filename, mime):
        url_hint = extract_url_hint_from_base64(content_base64)

    if not should_parse_attachment(
        filename=filename or None,
        mime=mime or None,
        persist_attachments=persist_attachments,
        custom_settings=custom_settings,
        url_hint=url_hint,
    ):
        return None

    if not content_base64:
        return None

    try:
        content_bytes = _decode_content(content_base64)
        parsed_text, _ = UniversalFileParser.parse(filename, content_bytes)
        if not parsed_text or not parsed_text.strip():
            return None
        parsed_text, _ = apply_attachment_text_limit(parsed_text, custom_settings=custom_settings)
        return filename, parsed_text
    except Exception as e:
        logger.error("Failed to parse document %s: %s", filename, e)
        return None


def parse_document_attachments(
    attachments: list | None,
    *,
    persist_attachments: bool = True,
    custom_settings: dict[str, Any] | None = None,
) -> dict[str, str]:
    """문서 첨부파일을 파싱하여 텍스트로 변환합니다."""
    if not attachments or not PARSER_AVAILABLE or not persist_attachments:
        return {}

    parsed_docs: dict[str, str] = {}
    for attachment in attachments:
        result = _parse_single_document(
            attachment,
            persist_attachments=persist_attachments,
            custom_settings=custom_settings,
        )
        if not result:
            continue
        filename, parsed_text = result
        parsed_docs[filename] = parsed_text
        logger.info("Parsed document %s: %d chars", filename, len(parsed_text))
    return parsed_docs


async def parse_document_attachments_async(
    attachments: list | None,
    *,
    persist_attachments: bool = True,
    custom_settings: dict[str, Any] | None = None,
) -> dict[str, str]:
    """동기 문서 파서를 별도 스레드에서 실행합니다."""
    if not attachments or not PARSER_AVAILABLE or not persist_attachments:
        return {}
    return await asyncio.to_thread(
        parse_document_attachments,
        attachments,
        persist_attachments=persist_attachments,
        custom_settings=custom_settings,
    )
