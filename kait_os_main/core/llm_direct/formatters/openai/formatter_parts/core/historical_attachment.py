"""Historical-attachment placeholder blocks for non-replayable OpenAI content."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

from typing import Any

from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_truncation import truncate_text_middle


class OpenAIHistoricalAttachmentMixin:
    """Project attachments the provider cannot replay into a text placeholder.

    The placeholder keeps filename, media type and ids so the model still sees
    that an attachment existed without leaking inline payload bytes.
    """

    @classmethod
    def _resolve_historical_attachment_filename(
        cls,
        part: dict[str, Any],
        *,
        reference: Any = None,
    ) -> str | None:
        filename = cls._first_non_empty_string(
            part.get("filename"),
            part.get("file_name"),
            part.get("name"),
        )
        if filename:
            return filename
        if isinstance(reference, str) and reference.strip().startswith("data:"):
            return None
        for candidate in (
            reference,
            part.get("file_url"),
            part.get("url"),
            part.get("reference"),
        ):
            derived = cls._extract_filename_from_reference(candidate)
            if derived:
                return derived
        return None

    @classmethod
    def _resolve_historical_attachment_file_id(
        cls,
        part: dict[str, Any],
        *payloads: dict[str, Any],
    ) -> str | None:
        values: list[Any] = [part.get("file_id"), part.get("openai_file_id")]
        values.extend(
            payload.get("file_id")
            for payload in payloads
            if isinstance(payload, dict)
        )
        return cls._first_non_empty_string(*values)

    @classmethod
    def _resolve_historical_attachment_id(
        cls,
        part: dict[str, Any],
        *payloads: dict[str, Any],
        file_id: str | None = None,
    ) -> str | None:
        values: list[Any] = [
            part.get("attachment_id"),
            part.get("attachmentId"),
            part.get("asset_id"),
            part.get("assetId"),
            part.get("id"),
        ]
        for payload in payloads:
            if not isinstance(payload, dict):
                continue
            values.extend(
                [
                    payload.get("attachment_id"),
                    payload.get("attachmentId"),
                    payload.get("asset_id"),
                    payload.get("assetId"),
                    payload.get("id"),
                ]
            )
        attachment_id = cls._first_non_empty_string(*values)
        if attachment_id and attachment_id != file_id:
            return attachment_id
        return None

    @classmethod
    def _safe_historical_attachment_reference(cls, reference: Any) -> str | None:
        if not isinstance(reference, str):
            return None
        normalized = reference.strip()
        if not normalized:
            return None
        if normalized.startswith("data:"):
            parsed_media_type, _payload = parse_base64_data_url(normalized)
            media_type = cls._normalize_file_media_type(parsed_media_type) or "unknown"
            return f"data:{media_type};base64,<omitted>"
        compact = "".join(normalized.split())
        if len(compact) > 64 and all(
            char.isalnum() or char in {"+", "/", "="} for char in compact
        ):
            return "<inline_base64_omitted>"
        if len(normalized) > 512:
            return " ".join(truncate_text_middle(normalized, max_chars=512).split())
        return normalized

    @classmethod
    def _infer_historical_attachment_type(
        cls,
        *,
        explicit_type: Any = None,
        mime_type: Any = None,
        filename: str | None = None,
    ) -> str:
        explicit_attachment_type: str | None = None
        if isinstance(explicit_type, str):
            normalized_type = explicit_type.strip().lower()
            alias_map = {
                "image_url": "image",
                "input_image": "image",
                "audio_url": "audio",
                "video_url": "video",
                "input_file": "file",
            }
            if normalized_type in alias_map:
                explicit_attachment_type = alias_map[normalized_type]
            if normalized_type in {"image", "audio", "video", "file"}:
                explicit_attachment_type = normalized_type
            if explicit_attachment_type in {"image", "audio", "video"}:
                return explicit_attachment_type

        normalized_mime = cls._normalize_file_media_type(mime_type)
        if normalized_mime:
            if normalized_mime.startswith("image/"):
                return "image"
            if normalized_mime.startswith("audio/"):
                return "audio"
            if normalized_mime.startswith("video/"):
                return "video"

        guessed = cls._guess_file_media_type_from_reference(filename)
        if guessed:
            if guessed.startswith("image/"):
                return "image"
            if guessed.startswith("audio/"):
                return "audio"
            if guessed.startswith("video/"):
                return "video"
        if explicit_attachment_type == "file":
            return "file"
        return "file"

    def _build_historical_attachment_block_part(
        self,
        *,
        part: dict[str, Any],
        text_type: str,
        omitted_reason: str,
        attachment_type: str | None = None,
        filename: str | None = None,
        mime_type: Any = None,
        file_id: str | None = None,
        attachment_id: str | None = None,
        reference: Any = None,
        payloads: tuple[dict[str, Any], ...] = (),
    ) -> dict[str, str]:
        resolved_file_id = file_id or self._resolve_historical_attachment_file_id(
            part, *payloads
        )
        resolved_attachment_id = attachment_id or self._resolve_historical_attachment_id(
            part, *payloads, file_id=resolved_file_id
        )
        resolved_filename = filename or self._resolve_historical_attachment_filename(
            part, reference=reference
        )
        reference_mime_type: str | None = None
        if isinstance(reference, str) and reference.strip().startswith("data:"):
            reference_mime_type = self._normalize_file_media_type(
                parse_base64_data_url(reference.strip())[0]
            )
        resolved_mime_type = (
            self._normalize_file_media_type(mime_type)
            or self._resolve_part_media_type_hint(part)
            or reference_mime_type
        )
        historical_attachment_type = (
            attachment_type
            or self._infer_historical_attachment_type(
                explicit_type=part.get("type"),
                mime_type=resolved_mime_type,
                filename=resolved_filename,
            )
        )
        payload = {
            "type": "historical_attachment",
            "attachment_type": historical_attachment_type,
            "source_type": (
                part.get("type") if isinstance(part.get("type"), str) else None
            ),
            "filename": resolved_filename,
            "mime_type": resolved_mime_type,
            "file_id": resolved_file_id,
            "attachment_id": resolved_attachment_id,
            "reference": self._safe_historical_attachment_reference(reference),
            "omitted_reason": omitted_reason,
        }
        return {
            "type": text_type,
            "text": "[historical_attachment]\n"
            + safe_json_dumps(payload, ensure_ascii=False, sort_keys=True),
        }
