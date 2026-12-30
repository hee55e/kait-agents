"""
Common Utilities - 공통 유틸리티 함수
중복 코드를 제거하고 재사용성을 높이기 위한 공통 함수 모음
"""

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


ATTACHMENT_TYPE_PREFIXES: dict[str, tuple[str, ...]] = {
    "images": ("image/",),
    "videos": ("video/",),
    "audio": ("audio/",),
    "documents": ("application/pdf", "text/", "application/msword", "application/vnd.openxmlformats"),
}


def convert_to_dict(items: list[Any] | None) -> list[dict] | None:
    """객체를 dict 형식으로 변환하는 공통 유틸리티

    다양한 형식의 객체를 일관된 dict 형식으로 변환합니다.
    - Pydantic 모델 (model_dump)
    - dataclass 또는 이전 Pydantic (dict)
    - 일반 dict
    - 기타 객체 (dict 변환 시도)

    Args:
        items: 변환할 객체 리스트

    Returns:
        변환된 dict 리스트 또는 None
    """
    if not items:
        return None

    converted = []
    for item in items:
        if hasattr(item, "model_dump"):
            # Pydantic v2 모델
            converted.append(item.model_dump())
        elif isinstance(item, dict):
            # 이미 dict 형식
            converted.append(item)
        else:
            # 기타 객체 변환 시도
            try:
                converted.append(dict(item))
            except (TypeError, ValueError) as e:
                logger.warning(f"Could not convert item to dict: {type(item)}, error: {e}")
                continue

    return converted if converted else None


def normalize_content(content: Any) -> dict:
    """콘텐츠를 표준 dict 형식으로 정규화

    Args:
        content: 다양한 형식의 콘텐츠

    Returns:
        정규화된 dict 형식
    """
    if isinstance(content, str):
        return {"text": content}
    elif isinstance(content, dict):
        return content
    elif hasattr(content, "model_dump"):
        return content.model_dump()
    elif hasattr(content, "to_dict"):
        return content.to_dict()
    elif isinstance(content, (bytes, bytearray, memoryview)):
        return {"text": bytes(content).decode("utf-8", errors="replace")}
    elif isinstance(content, (int, float, bool)):
        return {"text": json.dumps(content, ensure_ascii=False)}
    else:
        logger.warning("normalize_content received unsupported content type: %s", type(content).__name__)
        return {"text": ""}


# ============================================================================
# Attachment Field Normalization Utilities
# ============================================================================


def _coerce_attachment_to_dict(attachment: Any) -> dict[str, Any]:
    if isinstance(attachment, dict):
        return dict(attachment)

    if hasattr(attachment, "model_dump") and callable(attachment.model_dump):
        dumped = attachment.model_dump()
        if isinstance(dumped, dict):
            return dumped

    if hasattr(attachment, "dict") and callable(attachment.dict):
        dumped = attachment.dict()
        if isinstance(dumped, dict):
            return dumped

    coerced: dict[str, Any] = {}
    for key in ("filename", "name", "file_name", "content_base64", "base64", "data", "content", "mime", "mime_type", "content_type", "url", "id", "file_id"):
        if hasattr(attachment, key):
            coerced[key] = getattr(attachment, key)
    return coerced


def normalize_attachment_fields(attachment: Any) -> dict[str, Any]:
    """
    첨부파일 필드명을 표준화합니다.

    다양한 소스에서 오는 첨부파일 데이터를 일관된 필드명으로 변환합니다:
    - mime_type: MIME 타입 (표준)
    - content_base64: Base64 인코딩된 콘텐츠 (표준)
    - filename: 파일명 (표준)

    Args:
        attachment: 원본 첨부파일 데이터

    Returns:
        표준화된 첨부파일 데이터
    """
    source = _coerce_attachment_to_dict(attachment)
    if not source:
        return {}

    normalized = dict(source)

    # 1. MIME 타입 정규화 (mime_type이 표준, 하위호환 alias 유지)
    mime_type = source.get("mime_type") or source.get("mime") or source.get("content_type")
    if isinstance(mime_type, str) and mime_type:
        normalized.setdefault("mime_type", mime_type)
        normalized.setdefault("mime", mime_type)
        normalized.setdefault("content_type", mime_type)

    # 2. 콘텐츠 정규화 (content_base64가 표준, base64 alias 유지)
    content = source.get("content_base64") or source.get("data") or source.get("base64") or source.get("content")
    if isinstance(content, str) and content:
        normalized.setdefault("content_base64", content)
        normalized.setdefault("base64", content)

    # 3. 파일명 정규화 (filename이 표준, name/file_name alias 호환)
    filename = source.get("filename") or source.get("name") or source.get("file_name")
    if isinstance(filename, str) and filename:
        normalized.setdefault("filename", filename)

    return normalized


def get_attachment_mime_type(attachment: dict[str, Any], default: str = "application/octet-stream") -> str:
    """
    첨부파일의 MIME 타입을 안전하게 가져옵니다.

    Args:
        attachment: 첨부파일 데이터
        default: MIME 타입을 찾을 수 없을 때 기본값

    Returns:
        MIME 타입 문자열
    """
    return attachment.get("mime_type") or attachment.get("mime") or attachment.get("content_type") or default


def get_attachment_content(attachment: dict[str, Any]) -> str | None:
    """
    첨부파일의 base64 콘텐츠를 안전하게 가져옵니다.

    Args:
        attachment: 첨부파일 데이터

    Returns:
        Base64 인코딩된 콘텐츠 또는 None
    """
    return (
        attachment.get("content_base64")
        or attachment.get("data")
        or attachment.get("base64")
        or attachment.get("content")
    )


def filter_attachments_by_type(
    attachments: list[dict[str, Any]],
    type_filter: str | None,
) -> list[dict[str, Any]]:
    """Return attachments filtered by canonical type bucket.

    Unknown or empty type_filter preserves existing list semantics.
    """
    if not type_filter:
        return list(attachments)

    prefixes = ATTACHMENT_TYPE_PREFIXES.get(str(type_filter).lower().strip())
    if not prefixes:
        return list(attachments)

    result: list[dict[str, Any]] = []
    for attachment in attachments:
        mime = get_attachment_mime_type(attachment, default="").lower()
        if any(mime.startswith(prefix) for prefix in prefixes):
            result.append(attachment)
    return result
