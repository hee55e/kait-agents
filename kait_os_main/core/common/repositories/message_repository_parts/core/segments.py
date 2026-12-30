from typing import Any, cast

from kait_os_main.core.common.content import reorder_image_like_parts_before_text
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps


class MessageRepositoryHelperSegmentMixin:
    """User input segment and sanitization helpers."""

    @staticmethod
    def _build_segment_part_key(part: dict[str, Any]) -> tuple[str, str, str, str, str]:
        part_type = str(part.get("type") or "")
        filename = str(part.get("filename") or part.get("file_name") or "")
        mime = str(part.get("mime_type") or part.get("mime") or "")
        url = str(
            part.get("file_url")
            or part.get("reference")
            or part.get("audio_url")
            or part.get("video_url")
            or (part.get("image_url", {}) or {}).get("url")
            or part.get("url")
            or ""
        )
        text = part.get("text")
        if isinstance(text, str) and text:
            payload_hint = text
        else:
            data = part.get("data") or part.get("content_base64") or part.get("base64") or part.get("content")
            payload_hint = data[:64] if isinstance(data, str) else ""
        return (part_type, filename, mime, url, payload_hint)

    @staticmethod
    def _normalize_user_input_part(part: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(part, dict):
            return None
        part_type = part.get("type")
        if not isinstance(part_type, str) or not part_type:
            return None
        if part_type == "text":
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                return None
            return {"type": "text", "text": text}
        if part_type == "inline_data":
            mime = part.get("mime_type") or part.get("mime")
            data = part.get("data") or part.get("content_base64") or part.get("base64") or part.get("content")
            filename = part.get("filename") or part.get("file_name")
            if not ((isinstance(mime, str) and mime) or (isinstance(filename, str) and filename) or (isinstance(data, str) and data)):
                return None
            normalized_part: dict[str, Any] = {"type": "inline_data"}
            if isinstance(mime, str) and mime:
                normalized_part["mime_type"] = mime
            if isinstance(filename, str) and filename:
                normalized_part["filename"] = filename
                normalized_part["file_name"] = filename
            if isinstance(data, str) and data:
                normalized_part["data"] = data
            return normalized_part
        return cast(dict[str, Any], clone_json_value(part))

    @staticmethod
    def _media_kind_from_part(part: dict[str, Any]) -> str:
        part_type = str(part.get("type") or "")
        if part_type in {"image", "image_url"}:
            return "image"
        if part_type in {"audio", "audio_url"}:
            return "audio"
        if part_type in {"video", "video_url"}:
            return "video"
        if part_type == "inline_data":
            mime = str(part.get("mime_type") or part.get("mime") or "")
            if mime.startswith("image/"):
                return "image"
            if mime.startswith("audio/"):
                return "audio"
            if mime.startswith("video/"):
                return "video"
        return ""

    @staticmethod
    def _media_filename_from_part(part: dict[str, Any]) -> str:
        value = part.get("filename") or part.get("file_name")
        return str(value).strip() if isinstance(value, str) and value else ""

    @staticmethod
    def _media_mime_from_part(part: dict[str, Any]) -> str:
        value = part.get("mime_type") or part.get("mime")
        return str(value).strip() if isinstance(value, str) and value else ""

    @staticmethod
    def _media_url_from_part(part: dict[str, Any]) -> str:
        part_type = str(part.get("type") or "")
        if part_type == "image_url":
            image_payload = part.get("image_url")
            if isinstance(image_payload, dict):
                value = image_payload.get("url")
                if isinstance(value, str) and value.strip():
                    return value.strip()
        for key in ("audio_url", "video_url", "file_url", "reference", "url"):
            value = part.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @classmethod
    def _bind_media_reference_from_attachments(
        cls,
        *,
        content_part: dict[str, Any],
        media_attachment_parts: list[dict[str, Any]],
        used_attachment_indexes: set[int],
    ) -> dict[str, Any]:
        if not media_attachment_parts or not cls._content_part_is_media(content_part):
            return content_part

        if cls._media_url_from_part(content_part):
            return content_part

        part_kind = cls._media_kind_from_part(content_part)
        if not part_kind:
            return content_part

        part_filename = cls._media_filename_from_part(content_part)
        part_mime = cls._media_mime_from_part(content_part)
        matched_idx: int | None = None

        for idx, attachment_part in enumerate(media_attachment_parts):
            if idx in used_attachment_indexes:
                continue
            if cls._media_kind_from_part(attachment_part) != part_kind:
                continue

            attachment_filename = cls._media_filename_from_part(attachment_part)
            attachment_mime = cls._media_mime_from_part(attachment_part)
            if part_filename and attachment_filename and part_filename != attachment_filename:
                continue
            if part_mime and attachment_mime and part_mime != attachment_mime:
                continue
            if not cls._media_url_from_part(attachment_part):
                continue

            matched_idx = idx
            break

        if matched_idx is None:
            remaining_same_kind = [
                idx
                for idx, attachment_part in enumerate(media_attachment_parts)
                if idx not in used_attachment_indexes
                and cls._media_kind_from_part(attachment_part) == part_kind
                and cls._media_url_from_part(attachment_part)
            ]
            if len(remaining_same_kind) == 1:
                matched_idx = remaining_same_kind[0]

        if matched_idx is None:
            return content_part

        attachment_part = media_attachment_parts[matched_idx]
        attachment_url = cls._media_url_from_part(attachment_part)
        if not attachment_url:
            return content_part

        used_attachment_indexes.add(matched_idx)
        filename = part_filename or cls._media_filename_from_part(attachment_part)
        mime = part_mime or cls._media_mime_from_part(attachment_part)

        if part_kind == "image":
            bound: dict[str, Any] = {
                "type": "image_url",
                "image_url": {"url": attachment_url},
            }
        elif part_kind == "audio":
            bound = {
                "type": "audio",
                "audio_url": attachment_url,
            }
        elif part_kind == "video":
            bound = {
                "type": "video",
                "video_url": attachment_url,
            }
        else:
            return content_part

        if filename:
            bound["filename"] = filename
            bound["file_name"] = filename
        if mime:
            bound["mime_type"] = mime
        bound["reference"] = attachment_url
        return bound

    @classmethod
    def _build_user_input_segments(
        cls,
        content_parts: list[dict[str, Any]],
        attachments_metadata: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        segment_parts: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str, str, str]] = set()
        has_content_media = False
        media_attachment_parts: list[dict[str, Any]] = []
        used_media_attachment_indexes: set[int] = set()

        for attachment in attachments_metadata or []:
            part = cls._attachment_metadata_to_content_part(attachment)
            if not part:
                continue
            if cls._content_part_is_media(part):
                media_attachment_parts.append(part)

        for part in content_parts or []:
            normalized_part = cls._normalize_user_input_part(part)
            if not normalized_part:
                continue
            if cls._content_part_is_media(normalized_part):
                has_content_media = True
                normalized_part = cls._bind_media_reference_from_attachments(
                    content_part=normalized_part,
                    media_attachment_parts=media_attachment_parts,
                    used_attachment_indexes=used_media_attachment_indexes,
                )
            key = cls._build_segment_part_key(normalized_part)
            if key in seen:
                continue
            seen.add(key)
            segment_parts.append(normalized_part)

        for attachment in attachments_metadata or []:
            part = cls._attachment_metadata_to_content_part(attachment)
            if not part:
                continue
            if has_content_media and cls._content_part_is_media(part):
                continue
            key = cls._build_segment_part_key(part)
            if key in seen:
                continue
            seen.add(key)
            segment_parts.append(part)

        if not segment_parts:
            return []
        ordered_segment_parts = reorder_image_like_parts_before_text(segment_parts)
        return [{"type": "content", "content": ordered_segment_parts}]

    @staticmethod
    def _merge_user_input_segments(
        *,
        canonical_segments: list[dict[str, Any]] | None,
        existing_segments: Any,
    ) -> list[dict[str, Any]]:
        canonical: list[dict[str, Any]] = []
        if isinstance(canonical_segments, list):
            for segment in canonical_segments:
                if isinstance(segment, dict):
                    canonical.append(cast(dict[str, Any], clone_json_value(segment)))

        preserved_non_content: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        if isinstance(existing_segments, list):
            for segment in existing_segments:
                if not isinstance(segment, dict):
                    continue
                segment_type = normalize_segment_type(segment.get("type"))
                if segment_type == SegmentType.CONTENT.value:
                    continue
                key = f"{segment_type}:{safe_json_dumps(segment.get('content'))}"
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                preserved_non_content.append(cast(dict[str, Any], clone_json_value(segment)))

        if not canonical and not preserved_non_content:
            return []
        return canonical + preserved_non_content

    @classmethod
    def _strip_nul_chars(cls, value: Any, counter: list[int] | None = None) -> Any:
        if isinstance(value, str):
            nul_count = value.count("\x00")
            if nul_count:
                if counter is not None:
                    counter[0] += nul_count
                return value.replace("\x00", "")
            return value
        if isinstance(value, dict):
            cleaned: dict[Any, Any] = {}
            for key, item in value.items():
                clean_key = cls._strip_nul_chars(key, counter) if isinstance(key, str) else key
                cleaned[clean_key] = cls._strip_nul_chars(item, counter)
            return cleaned
        if isinstance(value, list):
            return [cls._strip_nul_chars(item, counter) for item in value]
        if isinstance(value, tuple):
            return tuple(cls._strip_nul_chars(item, counter) for item in value)
        if isinstance(value, set):
            return {cls._strip_nul_chars(item, counter) for item in value}
        return value
