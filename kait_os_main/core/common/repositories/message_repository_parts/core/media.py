import logging
from typing import Any

from kait_os_main.core.common.content import UniversalContent, ensure_ucf, to_content_parts
from kait_os_main.core.common.tool_result_normalizer import materialize_tool_result_content
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)

_MEDIA_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".svg",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".ogg",
    ".flac",
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".webm",
    ".m4v",
)


class MessageRepositoryHelperMediaMixin:
    """Attachment/media normalization and conversion helpers."""

    @staticmethod
    def _materialize_tool_content_for_storage(content: UniversalContent) -> UniversalContent:
        materialized = materialize_tool_result_content(content)
        if isinstance(materialized, dict):
            return [{"type": "text", "text": safe_json_dumps(materialized)}]
        if isinstance(materialized, list) and materialized and not any(
            isinstance(item, dict) and isinstance(item.get("type"), str) for item in materialized
        ):
            return [{"type": "text", "text": safe_json_dumps(materialized)}]
        return materialized if materialized is not None else ""

    def _convert_attachments(self, attachments: list[Any] | None) -> list[dict] | None:
        from kait_os_main.core.common import utils

        return utils.convert_to_dict(attachments)

    def _prepare_multimodal_content(self, content: UniversalContent) -> list[dict[str, Any]]:
        normalized = ensure_ucf(content)
        parts = to_content_parts(normalized)
        cleaned = []
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "text" and not part.get("text"):
                continue
            cleaned.append(part)
        return cleaned

    def _normalize_content_parts(self, content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(content_parts, list):
            return []

        normalized = []
        for part in content_parts:
            if not isinstance(part, dict) or not part:
                continue
            part_type = part.get("type")
            if not part_type:
                continue
            if part_type == "text" and not part.get("text", "").strip():
                continue
            normalized.append(part)
        return normalized

    @staticmethod
    def _infer_attachment_type(mime: str | None, declared_type: str | None = None) -> str:
        if declared_type:
            normalized_declared = declared_type.strip().lower()
            alias_map = {
                "image_url": "image",
                "audio_url": "audio",
                "video_url": "video",
                "file_url": "file",
            }
            if normalized_declared in alias_map:
                return alias_map[normalized_declared]
            if normalized_declared != "inline_data":
                return normalized_declared
        if not mime:
            return "file"
        if mime.startswith("image/"):
            return "image"
        if mime.startswith("audio/"):
            return "audio"
        if mime.startswith("video/"):
            return "video"
        return "file"

    @classmethod
    def _sanitize_attachments_for_metadata(cls, attachments: list[Any] | None) -> list[dict[str, Any]]:
        if not attachments:
            return []

        sanitized: list[dict[str, Any]] = []
        for attachment in attachments:
            item = attachment
            if not isinstance(item, dict):
                if hasattr(item, "model_dump"):
                    item = item.model_dump()
                elif hasattr(item, "dict"):
                    item = item.dict()
                else:
                    try:
                        item = dict(item)
                    except Exception:
                        continue

            if not isinstance(item, dict):
                continue

            filename = item.get("filename") or item.get("file_name")
            mime = item.get("mime") or item.get("mime_type")
            url = item.get("url") or item.get("file_url") or item.get("reference")
            declared_type = item.get("type")
            size = item.get("size") or item.get("size_bytes")

            payload: dict[str, Any] = {
                "type": cls._infer_attachment_type(
                    mime if isinstance(mime, str) else None,
                    declared_type if isinstance(declared_type, str) else None,
                ),
            }
            if isinstance(filename, str) and filename:
                payload["filename"] = filename
            if isinstance(mime, str) and mime:
                payload["mime"] = mime
            if isinstance(url, str) and url:
                payload["url"] = url
            if isinstance(size, (int, float)) and size >= 0:
                payload["size"] = int(size)

            sanitized.append(payload)
        return sanitized

    @classmethod
    def _extract_attachments_from_content_parts(cls, content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not content_parts:
            return []

        extracted: list[dict[str, Any]] = []
        for part in content_parts:
            if not isinstance(part, dict):
                continue

            part_type = part.get("type")
            if part_type == "text":
                continue

            filename = part.get("filename") or part.get("file_name")
            mime = part.get("mime") or part.get("mime_type")
            reference: str | None = None

            if part_type == "image_url" and isinstance(part.get("image_url"), dict):
                maybe_url = part.get("image_url", {}).get("url")
                if isinstance(maybe_url, str) and maybe_url:
                    reference = maybe_url
            elif part_type in {"audio", "audio_url"}:
                maybe_url = part.get("audio_url") or part.get("url")
                if isinstance(maybe_url, str) and maybe_url:
                    reference = maybe_url
            elif part_type in {"video", "video_url"}:
                maybe_url = part.get("video_url") or part.get("url")
                if isinstance(maybe_url, str) and maybe_url:
                    reference = maybe_url
            elif part_type in {"file", "file_url"}:
                maybe_url = part.get("file_url") or part.get("url") or part.get("reference")
                if isinstance(maybe_url, str) and maybe_url:
                    reference = maybe_url
            elif isinstance(part.get("url"), str) and part.get("url"):
                reference = part.get("url")

            payload: dict[str, Any] = {
                "type": cls._infer_attachment_type(
                    mime if isinstance(mime, str) else None,
                    part_type if isinstance(part_type, str) else None,
                ),
            }
            if isinstance(filename, str) and filename:
                payload["filename"] = filename
            if isinstance(mime, str) and mime:
                payload["mime"] = mime
            if reference:
                payload["url"] = reference

            extracted.append(payload)
        return extracted

    @staticmethod
    def _merge_attachment_metadata(*groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str, str]] = set()
        for group in groups:
            if not group:
                continue
            for item in group:
                if not isinstance(item, dict):
                    continue
                normalized: dict[str, Any] = {"type": str(item.get("type") or "file")}
                if isinstance(item.get("filename"), str) and item.get("filename"):
                    normalized["filename"] = item.get("filename")
                if isinstance(item.get("mime"), str) and item.get("mime"):
                    normalized["mime"] = item.get("mime")
                if isinstance(item.get("url"), str) and item.get("url"):
                    normalized["url"] = item.get("url")
                if isinstance(item.get("size"), int) and item.get("size") >= 0:
                    normalized["size"] = item.get("size")
                dedupe_key = (
                    str(normalized.get("type", "")),
                    str(normalized.get("filename", "")),
                    str(normalized.get("mime", "")),
                    str(normalized.get("url", "")),
                )
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                merged.append(normalized)
        return merged

    @classmethod
    def _attachment_metadata_to_content_part(cls, attachment: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(attachment, dict):
            return None
        filename = attachment.get("filename")
        if not isinstance(filename, str) or not filename:
            filename = None
        mime = attachment.get("mime") or attachment.get("mime_type")
        if not isinstance(mime, str) or not mime:
            mime = None
        reference = attachment.get("url") or attachment.get("file_url") or attachment.get("reference")
        if not isinstance(reference, str) or not reference:
            reference = None

        declared_type = attachment.get("type")
        kind = cls._infer_attachment_type(
            mime if isinstance(mime, str) else None,
            declared_type if isinstance(declared_type, str) else None,
        )

        if kind == "image" and reference:
            return {
                "type": "image_url",
                "image_url": {"url": reference},
                "filename": filename,
                "file_name": filename,
                "mime_type": mime,
                "reference": reference,
            }
        if kind == "audio" and reference:
            return {
                "type": "audio",
                "audio_url": reference,
                "filename": filename,
                "file_name": filename,
                "mime_type": mime,
                "reference": reference,
            }
        if kind == "video" and reference:
            return {
                "type": "video",
                "video_url": reference,
                "filename": filename,
                "file_name": filename,
                "mime_type": mime,
                "reference": reference,
            }
        if kind in {"image", "audio", "video"}:
            return None
        if not (filename or mime or reference):
            return None

        payload: dict[str, Any] = {"type": "file"}
        if filename:
            payload["filename"] = filename
            payload["file_name"] = filename
        if mime:
            payload["mime_type"] = mime
        if reference:
            payload["file_url"] = reference
            payload["reference"] = reference
        return payload

    @staticmethod
    def _content_part_is_media(part: dict[str, Any]) -> bool:
        if not isinstance(part, dict):
            return False

        part_type = part.get("type")
        if part_type in {"image_url", "audio", "audio_url", "video", "video_url"}:
            return True

        if part_type == "inline_data":
            mime = part.get("mime_type") or part.get("mime")
            if isinstance(mime, str) and (
                mime.startswith("image/") or mime.startswith("audio/") or mime.startswith("video/")
            ):
                return True
            filename = part.get("filename") or part.get("file_name")
            if isinstance(filename, str):
                return filename.lower().endswith(_MEDIA_EXTENSIONS)
        return False
