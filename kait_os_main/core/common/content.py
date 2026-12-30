"""Common helpers for the Universal Content Format (UCF).

The platform gradually migrates all conversational payloads to UCF so that
textual and multimodal data share a single representation.  This module offers
lightweight utilities that can be used across the stack without introducing
additional dependencies.

UCF rules:
    * Pure text may remain a bare string for backward compatibility.
    * Rich content is represented as a list of dict parts that align with modern
      LLM chat APIs (e.g. OpenAI "text" / "image_url" parts).

DSL Readiness:
    * Content part types use ContentPartType enum from kait_os_main.core.common.enums
    * Type comparisons use explicit enum values, not magic strings
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping
from typing import Protocol, TypeAlias

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.media_probe import attach_duration_to_part

ContentPart: TypeAlias = dict[str, object]
UniversalContent: TypeAlias = str | list[ContentPart]


class AttachmentModelDumpLike(Protocol):
    def model_dump(self) -> Mapping[str, object]: ...


class AttachmentDictLike(Protocol):
    def dict(self) -> Mapping[str, object]: ...


AttachmentLike: TypeAlias = Mapping[str, object] | AttachmentModelDumpLike | AttachmentDictLike


def attachment_to_mapping(value: AttachmentLike) -> Mapping[str, object] | None:
    """Normalize supported attachment carriers into a mapping payload."""

    if isinstance(value, Mapping):
        return value

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, Mapping):
            return dumped

    dict_dump = getattr(value, "dict", None)
    if callable(dict_dump):
        dumped = dict_dump()
        if isinstance(dumped, Mapping):
            return dumped

    return None


# Cache enum values for performance (avoid repeated .value access)
_TEXT_TYPE = ContentPartType.TEXT.value
_THINKING_TYPE = "thinking"
_REASONING_TYPE = "reasoning"
_NON_VISIBLE_TEXT_PART_TYPES = frozenset({_THINKING_TYPE, _REASONING_TYPE})
_INLINE_DATA_TYPE = "inline_data"
_MEDIA_PART_TYPES = frozenset(
    {
        ContentPartType.IMAGE_URL.value,
        ContentPartType.IMAGE.value,
        ContentPartType.AUDIO.value,
        ContentPartType.VIDEO.value,
        ContentPartType.FILE.value,
        _INLINE_DATA_TYPE,
    }
)

_BINARY_SIGNATURE_MIME_MAP: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "audio/wav"),
    (b"%PDF-", "application/pdf"),
    (b"PK\x03\x04", "application/zip"),
    (b"\x1f\x8b\x08", "application/gzip"),
)


def _normalize_text(value: object) -> str:
    """Coerce an arbitrary value into a text string."""

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        # Text extraction must never make an invalid payload appear valid by
        # silently dropping undecodable bytes.  Normalization callers should
        # route bytes through ``_normalize_bytes_part`` first so invalid UTF-8
        # is preserved losslessly as inline_data.
        return value.decode("utf-8", errors="strict")
    if isinstance(value, (int, float, bool)):
        return json.dumps(value, ensure_ascii=False)
    return ""


def is_media_part(part: object) -> bool:
    """Return True when the UCF part is an actual multimodal/media payload."""
    if not isinstance(part, dict):
        return False
    return str(part.get("type") or "").strip().lower() in _MEDIA_PART_TYPES


def ensure_ucf(value: object) -> UniversalContent:
    """Normalize an arbitrary payload into the Universal Content Format."""

    if value is None:
        return ""

    if isinstance(value, bytes):
        return [_normalize_bytes_part(value)]

    if isinstance(value, list):
        normalized: list[ContentPart] = []
        for item in value:
            if item is None:
                continue
            normalized.append(_normalize_part(item))
        return normalized

    if isinstance(value, dict):
        return [_normalize_part(value)]

    if isinstance(value, str):
        return value

    return _normalize_text(value)


def to_content_parts(value: UniversalContent) -> list[ContentPart]:
    """Convert UCF payload into an explicit list of content parts."""

    if isinstance(value, bytes):
        return [_normalize_bytes_part(value)]

    if isinstance(value, list):
        return [_normalize_part(item) for item in value if item is not None]

    if isinstance(value, dict):
        return [_normalize_part(value)]

    # Treat bare strings (or other scalars) as a single text part.
    return [{"type": _TEXT_TYPE, "text": _normalize_text(value)}]


def _is_text_like_content_part(part: ContentPart) -> bool:
    return (
        str(part.get("type") or "").strip().lower() == _TEXT_TYPE
        and isinstance(part.get("text"), str)
        and bool(str(part.get("text") or "").strip())
    )


def _is_image_like_content_part(part: ContentPart) -> bool:
    part_type = str(part.get("type") or "").strip().lower()
    if part_type in {ContentPartType.IMAGE.value, ContentPartType.IMAGE_URL.value}:
        return True
    if part_type == _INLINE_DATA_TYPE:
        mime = str(part.get("mime_type") or part.get("mime") or "").strip().lower()
        return mime.startswith("image/")
    if part_type == ContentPartType.FILE.value:
        mime = str(part.get("mime_type") or part.get("mime") or "").strip().lower()
        return mime.startswith("image/")
    return False


def reorder_image_like_parts_before_text(parts: list[ContentPart]) -> list[ContentPart]:
    """Reorder same-turn image-like content parts before text-like parts.

    Only image-like and text-like parts participate in reordering.
    Other part types stay at their original indices. Relative order is preserved
    within the image group and within the text group.
    """

    image_parts: list[ContentPart] = []
    text_parts: list[ContentPart] = []
    reorderable_indices: list[int] = []

    for index, part in enumerate(parts):
        if not isinstance(part, dict):
            continue
        if _is_image_like_content_part(part):
            image_parts.append(part)
            reorderable_indices.append(index)
            continue
        if _is_text_like_content_part(part):
            text_parts.append(part)
            reorderable_indices.append(index)

    if not image_parts or not text_parts:
        return parts

    reordered = list(parts)
    replacements = [*image_parts, *text_parts]
    for slot_index, replacement in zip(reorderable_indices, replacements, strict=False):
        reordered[slot_index] = replacement
    return reordered


def extract_text(value: UniversalContent) -> str:
    """Extract the textual portion from a UCF payload."""

    if isinstance(value, str):
        return value

    if isinstance(value, list):
        text_chunks: list[str] = []
        for item in value:
            if isinstance(item, dict) and item.get("type") == _TEXT_TYPE:
                text_chunks.append(_normalize_text(item.get("text")))
            elif isinstance(item, str):
                text_chunks.append(_normalize_text(item))
        return " ".join(chunk for chunk in text_chunks if chunk).strip()

    if isinstance(value, dict):
        part_type = str(value.get("type") or "").strip().lower()
        if part_type in _NON_VISIBLE_TEXT_PART_TYPES:
            return ""
        if "text" in value:
            return _normalize_text(value.get("text"))
        if "content" in value:
            return extract_text(value.get("content"))

    return _normalize_text(value)


def has_visible_content(value: object) -> bool:
    """Return True when payload contains visible text or non-text content parts."""

    if value in (None, "", []):
        return False

    if isinstance(value, str):
        return bool(value.strip())

    if isinstance(value, list):
        return any(has_visible_content(item) for item in value)

    if isinstance(value, dict):
        part_type = str(value.get("type") or "").strip().lower()
        if part_type in _NON_VISIBLE_TEXT_PART_TYPES:
            return False
        if part_type and part_type != _TEXT_TYPE:
            return True
        text_value = value.get("text")
        if isinstance(text_value, str) and text_value.strip():
            return True
        for key in ("content", "output", "message"):
            if has_visible_content(value.get(key)):
                return True
        return False

    return True


def extract_thinking_parts(value: UniversalContent) -> list[ContentPart]:
    """Extract explicit thinking parts from UCF payload."""

    thinking_parts: list[ContentPart] = []
    for item in to_content_parts(value):
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").strip().lower() != _THINKING_TYPE:
            continue

        normalized = dict(item)
        if "thinking" not in normalized:
            for key in ("text", "content"):
                text_value = _normalize_text(normalized.get(key))
                if text_value:
                    normalized["thinking"] = text_value
                    break
        thinking_parts.append(normalized)
    return thinking_parts


def extract_thinking_text(value: UniversalContent) -> str:
    """Extract visible thinking text from explicit thinking parts only."""

    chunks: list[str] = []
    for item in extract_thinking_parts(value):
        for key in ("thinking", "text", "content"):
            text_value = _normalize_text(item.get(key))
            if text_value:
                chunks.append(text_value)
                break
    return "\n".join(chunk for chunk in chunks if chunk).strip()


def has_thinking_parts(value: UniversalContent) -> bool:
    """Return True when payload contains at least one explicit thinking part."""

    return bool(extract_thinking_parts(value))


def extract_provider_preserved_assistant_content_from_metadata(metadata: object) -> UniversalContent | None:
    """Return provider-preserved assistant content snapshot from metadata when present.

    Some providers emit structured assistant blocks during streaming before the
    final message object is available. These blocks must remain structured so
    interrupted persistence and replay can preserve provider-native continuity
    fields such as Anthropic thinking signatures.
    """

    if not isinstance(metadata, dict):
        return None

    anthropic_blocks = metadata.get("anthropic_assistant_blocks")
    if isinstance(anthropic_blocks, list) and anthropic_blocks:
        return ensure_ucf(anthropic_blocks)

    return None


def merge_parts(parts: Iterable[UniversalContent]) -> UniversalContent:
    """Merge multiple UCF payloads into a single payload."""
    merged: list[ContentPart] = []
    text_fragments: list[str] = []
    has_non_text = False

    for part in parts:
        if part is None:
            continue

        if isinstance(part, str):
            text_value = _normalize_text(part)
            if not text_value:
                continue
            text_fragments.append(text_value)
            # 순서 보존: 문자열도 즉시 text part로 삽입
            merged.append({"type": _TEXT_TYPE, "text": text_value})
            continue

        for item in to_content_parts(part):
            item_type = item.get("type")
            if item_type == _TEXT_TYPE:
                text_value = _normalize_text(item.get("text"))
                if not text_value:
                    continue
                text_fragments.append(text_value)
                merged.append({"type": _TEXT_TYPE, "text": text_value})
            else:
                has_non_text = True
                merged.append(item)

    if not merged:
        return ""

    # 텍스트만 있는 경우에는 기존 호환성을 위해 문자열로 반환
    if not has_non_text:
        if len(text_fragments) == 1:
            return text_fragments[0]
        if text_fragments:
            return "\n\n".join(text_fragments)
        return ""

    return merged


def _detect_mime_type_for_bytes(payload: bytes) -> str:
    """Detect a conservative MIME type from raw bytes using common signatures."""

    for signature, mime_type in _BINARY_SIGNATURE_MIME_MAP:
        if payload.startswith(signature):
            return mime_type
    return "application/octet-stream"


def _encode_bytes_as_inline_data(payload: bytes, *, mime_type: str) -> ContentPart:
    """Encode bytes as lossless inline_data part (base64 payload)."""

    return {
        "type": _INLINE_DATA_TYPE,
        "mime_type": mime_type,
        "data": base64.b64encode(payload).decode("ascii"),
    }


def _normalize_bytes_part(payload: bytes) -> ContentPart:
    """Normalize bytes without silent corruption.

    Strategy:
    - Known binary signatures -> inline_data with explicit MIME.
    - Otherwise, decode as strict UTF-8 only; on failure, keep bytes lossless.
    """

    mime_type = _detect_mime_type_for_bytes(payload)
    if mime_type != "application/octet-stream":
        return _encode_bytes_as_inline_data(payload, mime_type=mime_type)

    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return _encode_bytes_as_inline_data(payload, mime_type=mime_type)

    return {"type": _TEXT_TYPE, "text": text}


def _normalize_part(item: object) -> ContentPart:
    """Best-effort conversion of a single part into dict form."""

    if isinstance(item, dict):
        # Avoid mutating caller-owned dictionaries in place.
        normalized = dict(item)
        text_value = normalized.get("text")
        if isinstance(text_value, bytes):
            declared_type = str(normalized.get("type") or "").strip().lower()
            if declared_type not in {"", _TEXT_TYPE}:
                # Never turn provider/internal non-text parts (especially
                # thinking/reasoning) into visible media merely because their
                # auxiliary text field contains invalid bytes.
                normalized["text"] = text_value.decode("utf-8", errors="strict")
            else:
                normalized_text_part = _normalize_bytes_part(text_value)
                if normalized_text_part.get("type") == _TEXT_TYPE:
                    normalized["text"] = normalized_text_part["text"]
                else:
                    # A declared text part containing non-text bytes is not
                    # valid text. Preserve the payload losslessly and make its
                    # actual binary nature explicit instead of dropping bytes.
                    normalized.pop("text", None)
                    normalized.update(normalized_text_part)
        if "type" not in normalized:
            if "text" in normalized:
                normalized["type"] = _TEXT_TYPE
            elif "content" in normalized:
                normalized["type"] = _TEXT_TYPE
        return normalized

    if isinstance(item, str):
        return {"type": _TEXT_TYPE, "text": item}

    if isinstance(item, bytes):
        return _normalize_bytes_part(item)

    return {"type": _TEXT_TYPE, "text": _normalize_text(item)}


def is_multimodal(content: UniversalContent) -> bool:
    """Check if UCF content contains actual multimodal media parts.

    Args:
        content: UCF payload (string or list of content parts)

    Returns:
        True if content contains media parts (images, audio, video, files, etc.)

    Examples:
        >>> is_multimodal("Hello")
        False
        >>> is_multimodal([{"type": "text", "text": "Hello"}])
        False
        >>> is_multimodal([{"type": "text", "text": "Hi"}, {"type": "image_url", ...}])
        True
    """
    if isinstance(content, str):
        return False

    if isinstance(content, list):
        for part in content:
            if is_media_part(part):
                return True

    return False


def build_multimodal_ucf(text: str, attachments: list[AttachmentLike] | None = None) -> UniversalContent:
    """Build a UCF payload from text and a list of attachments.

    Standardizes multimodal input construction.

    Args:
        text: Main text prompt.
        attachments: List of attachments (expecting keys: 'mime_type', 'content_base64').

    Returns:
        UCF payload (str or List[ContentPart]).
    """
    if not attachments:
        return text

    parts: list[ContentPart] = [{"type": _TEXT_TYPE, "text": text}]

    for att in attachments:
        source = attachment_to_mapping(att)
        if source is None:
            continue

        mime = str(source.get("mime_type") or source.get("mime") or "")
        payload = source.get("content_base64") or source.get("data")
        if not payload:
            continue
        if mime.startswith("image/") or mime.startswith("audio/") or mime.startswith("video/"):
            part: ContentPart = {"type": "inline_data", "mime_type": mime, "data": payload}
            # Audio/video is billed and budgeted by duration, which was measured
            # once at ingest and recorded against the attachment URL. Carrying it
            # onto the part is what lets the token counter price the clip instead
            # of falling back to a flat per-part cost.
            raw_url = source.get("url") or source.get("reference")
            parts.append(attach_duration_to_part(part, url=raw_url if isinstance(raw_url, str) else None))

    if len(parts) == 1:
        return text

    return parts
