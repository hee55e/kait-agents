"""Media-type, URL and file-reference resolution for OpenAI-bound content parts."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

import base64
import ipaddress
import logging
import mimetypes
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import unquote, urlparse

from kait_os_main.core.common.handlers.multimodal_parts.execution.image import (
    ImageNormalizationError,
    normalize_base64_image_for_model,
    prepare_base64_image_for_provider,
)
from kait_os_main.core.common.image_media_type import parse_base64_data_url

logger = logging.getLogger(__name__)


class OpenAIMediaTypeMixin:
    """Resolve media types, filenames and provider-safe image payloads.

    Owns the Responses API media-type tables and every helper that decides
    whether a reference is fetchable, what its media type is, and how an
    inline payload is normalized before it is handed to the provider.
    """

    _RESPONSES_SUPPORTED_IMAGE_MEDIA_TYPES = frozenset(
        {"image/jpeg", "image/png", "image/gif", "image/webp"}
    )

    _RESPONSES_FILE_MEDIA_TYPES_BY_EXTENSION = {
        ".csv": "text/csv",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".htm": "text/html",
        ".html": "text/html",
        ".hwp": "application/haansofthwp",
        ".hwpx": "application/haansofthwpx",
        ".json": "application/json",
        ".md": "text/markdown",
        ".pdf": "application/pdf",
        ".ppt": "application/vnd.ms-powerpoint",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".text": "text/plain",
        ".txt": "text/plain",
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }

    _RESPONSES_FILE_MEDIA_TYPE_ALIASES = {
        "application/haansoftdocx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/haansoftpptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/haansoftxlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }

    _RESPONSES_UNSUPPORTED_FILE_MEDIA_TYPES = frozenset(
        {
            "application/haansofthwp",
            "application/haansofthwpx",
            "application/vnd.hancom.hwp",
            "application/vnd.hancom.hwpx",
            "application/x-hwp",
            "application/x-hwpx",
            "application/zip",
            "application/x-zip",
            "application/x-zip-compressed",
        }
    )

    # GPT-6.3 Astra audio understanding: the only accepted container/media-type
    # pairs on the Responses wire. `.pcm` is raw audio and additionally requires
    # an explicit ``format`` object (type + sample_rate) on the audio item.
    _RESPONSES_AUDIO_MEDIA_TYPES_BY_EXTENSION = {
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".webm": "audio/webm",
        ".ogg": "audio/ogg",
        ".pcm": "audio/pcm",
    }

    _RESPONSES_SUPPORTED_AUDIO_MEDIA_TYPES = frozenset(
        _RESPONSES_AUDIO_MEDIA_TYPES_BY_EXTENSION.values()
    )

    # Raw PCM contract: mono, signed 16-bit little-endian, 8000-48000 Hz.
    _RESPONSES_RAW_PCM_MEDIA_TYPE = "audio/pcm"
    _RESPONSES_RAW_PCM_MIN_SAMPLE_RATE = 8000
    _RESPONSES_RAW_PCM_MAX_SAMPLE_RATE = 48000
    _RESPONSES_RAW_PCM_DEFAULT_SAMPLE_RATE = 16000

    @classmethod
    def _resolve_responses_audio_media_type(
        cls,
        *,
        mime_type: Any = None,
        filename: str | None = None,
        reference: str | None = None,
    ) -> str | None:
        """Resolve an audio media type from the audio-only extension table.

        Deliberately separate from ``_resolve_responses_file_media_type``: audio
        media types are rejected on the ``input_file`` path, so they must never
        leak into the generic file resolver.
        """
        normalized_explicit = cls._normalize_file_media_type(mime_type)
        if normalized_explicit in cls._RESPONSES_SUPPORTED_AUDIO_MEDIA_TYPES:
            return normalized_explicit

        for candidate in (filename, reference):
            if not isinstance(candidate, str):
                continue
            candidate_reference = candidate.strip()
            if not candidate_reference:
                continue
            try:
                parsed = urlparse(candidate_reference)
            except Exception:
                parsed = None
            candidate_path = (
                parsed.path
                if parsed and (parsed.scheme or parsed.netloc)
                else candidate_reference.split("?", 1)[0]
            )
            normalized_path = unquote(str(candidate_path or "").strip())
            for suffix in (
                PurePosixPath(normalized_path.replace("\\", "/")).suffix.lower(),
                PureWindowsPath(normalized_path).suffix.lower(),
            ):
                media_type = cls._RESPONSES_AUDIO_MEDIA_TYPES_BY_EXTENSION.get(suffix)
                if media_type:
                    return media_type

        if normalized_explicit and normalized_explicit.startswith("audio/"):
            return normalized_explicit
        return None

    @classmethod
    def _resolve_responses_audio_format(
        cls,
        *,
        media_type: str | None,
        raw_format: Any = None,
        sample_rate: Any = None,
    ) -> dict[str, Any] | None:
        """Build the ``format`` object an audio item needs.

        Only raw PCM requires it; container formats carry their own header and
        must not send a format object. Returning ``None`` means "omit the key".
        """
        explicit: dict[str, Any] = {}
        if isinstance(raw_format, dict):
            explicit = dict(raw_format)
        elif isinstance(raw_format, str) and raw_format.strip():
            explicit = {"type": raw_format.strip()}

        resolved_type = cls._normalize_file_media_type(explicit.get("type")) or media_type
        if resolved_type != cls._RESPONSES_RAW_PCM_MEDIA_TYPE:
            return None

        raw_sample_rate = explicit.get("sample_rate", sample_rate)
        resolved_sample_rate = cls._RESPONSES_RAW_PCM_DEFAULT_SAMPLE_RATE
        if isinstance(raw_sample_rate, bool):
            raw_sample_rate = None
        if isinstance(raw_sample_rate, (int, float)):
            candidate_rate = int(raw_sample_rate)
            if (
                cls._RESPONSES_RAW_PCM_MIN_SAMPLE_RATE
                <= candidate_rate
                <= cls._RESPONSES_RAW_PCM_MAX_SAMPLE_RATE
            ):
                resolved_sample_rate = candidate_rate
            else:
                logger.warning(
                    "[OpenAIFormatter] Clamping out-of-contract audio sample_rate=%s to %s (8000-48000 Hz)",
                    raw_sample_rate,
                    cls._RESPONSES_RAW_PCM_DEFAULT_SAMPLE_RATE,
                )
        elif raw_sample_rate is not None:
            logger.warning(
                "[OpenAIFormatter] Ignoring non-numeric audio sample_rate=%r",
                raw_sample_rate,
            )

        return {"type": cls._RESPONSES_RAW_PCM_MEDIA_TYPE, "sample_rate": resolved_sample_rate}

    @staticmethod
    def _is_http_url(value: str) -> bool:
        try:
            parsed = urlparse(value)
        except Exception:
            return False
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    @classmethod
    def _is_provider_fetchable_http_url(cls, value: str) -> bool:
        """Return whether a URL is safe to hand to a remote model provider for fetch.

        The Responses API validates fetched `input_image.image_url` bytes provider-side.
        Local/private runtime URLs often resolve to auth pages, dev servers, or an
        unreachable loopback from the provider's network; passing them through can
        abort the whole stream with provider-level "invalid image data" errors.
        """
        if not cls._is_http_url(value):
            return False
        try:
            parsed = urlparse(value)
        except Exception:
            return False
        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            return False
        if hostname in {"localhost", "localhost.localdomain", "host.docker.internal"}:
            return False
        if hostname.endswith(".localhost") or hostname.endswith(".local"):
            return False
        try:
            ip = ipaddress.ip_address(hostname)
        except ValueError:
            return True
        return not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )

    @classmethod
    def _normalize_file_media_type(cls, media_type: Any) -> str | None:
        if not isinstance(media_type, str):
            return None
        normalized = media_type.split(";", 1)[0].strip().lower()
        if not normalized:
            return None
        return cls._RESPONSES_FILE_MEDIA_TYPE_ALIASES.get(normalized, normalized)

    def _prepare_provider_image_payload(
        self,
        value: Any,
        *,
        normalize_to_jpeg: bool = False,
    ) -> tuple[str, str] | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            # Keep raster validation and the decoded-byte guard even when the
            # provider opts out of the shared long-edge resize.
            dimension_options = (
                {"max_long_edge": 0} if self._preserve_input_image_dimensions else {}
            )
            payload, media_type = prepare_base64_image_for_provider(
                value,
                supported_mime_types=self._RESPONSES_SUPPORTED_IMAGE_MEDIA_TYPES,
                **dimension_options,
            )
            if not normalize_to_jpeg:
                return payload, media_type
            return normalize_base64_image_for_model(
                f"data:{media_type};base64,{payload}"
            )
        except ImageNormalizationError as exc:
            logger.warning("[OpenAIFormatter] Dropping invalid provider-bound image: %s", exc)
            return None

    @classmethod
    def _guess_file_media_type_from_reference(cls, reference: Any) -> str | None:
        if not isinstance(reference, str):
            return None
        candidate_reference = reference.strip()
        if not candidate_reference:
            return None

        try:
            parsed = urlparse(candidate_reference)
        except Exception:
            parsed = None

        candidate_path = (
            parsed.path
            if parsed and (parsed.scheme or parsed.netloc)
            else candidate_reference.split("?", 1)[0]
        )
        normalized_path = unquote(str(candidate_path or "").strip())
        suffix_candidates = (
            PurePosixPath(normalized_path.replace("\\", "/")).suffix.lower(),
            PureWindowsPath(normalized_path).suffix.lower(),
        )
        for suffix in suffix_candidates:
            media_type = cls._RESPONSES_FILE_MEDIA_TYPES_BY_EXTENSION.get(suffix)
            if media_type:
                return media_type

        guessed_media_type, _ = mimetypes.guess_type(normalized_path or candidate_reference)
        return cls._normalize_file_media_type(guessed_media_type)

    @classmethod
    def _normalize_inline_file_data(
        cls, file_data: Any
    ) -> tuple[str | None, str | None]:
        if not isinstance(file_data, str):
            return None, None

        candidate_file_data = file_data.strip()
        if not candidate_file_data:
            return None, None

        parsed_media_type, parsed_payload = parse_base64_data_url(candidate_file_data)
        normalized_parsed_media_type = cls._normalize_file_media_type(parsed_media_type)
        if candidate_file_data.startswith("data:"):
            if not isinstance(parsed_payload, str) or not parsed_payload.strip():
                return None, normalized_parsed_media_type
            candidate_file_data = parsed_payload.strip()
        elif isinstance(parsed_payload, str) and parsed_payload.strip():
            candidate_file_data = parsed_payload.strip()

        normalized_payload = "".join(candidate_file_data.split())
        if not normalized_payload:
            return None, normalized_parsed_media_type

        padding = "=" * (-len(normalized_payload) % 4)
        try:
            base64.b64decode(normalized_payload + padding, validate=True)
        except Exception:
            return None, normalized_parsed_media_type
        return normalized_payload + padding, normalized_parsed_media_type

    @classmethod
    def _resolve_responses_file_media_type(
        cls,
        *,
        mime_type: Any = None,
        filename: str | None = None,
        file_url: str | None = None,
        parsed_media_type: str | None = None,
    ) -> str | None:
        normalized_parsed_media_type = cls._normalize_file_media_type(parsed_media_type)
        if (
            normalized_parsed_media_type
            and normalized_parsed_media_type != "application/octet-stream"
        ):
            return normalized_parsed_media_type

        normalized_explicit_media_type = cls._normalize_file_media_type(mime_type)
        if (
            normalized_explicit_media_type
            and normalized_explicit_media_type != "application/octet-stream"
        ):
            return normalized_explicit_media_type

        for candidate in (filename, file_url):
            guessed_media_type = cls._guess_file_media_type_from_reference(candidate)
            if guessed_media_type:
                return guessed_media_type

        return normalized_parsed_media_type or normalized_explicit_media_type

    @staticmethod
    def _extract_filename_from_reference(reference: Any) -> str | None:
        if not isinstance(reference, str):
            return None

        raw_reference = reference.strip()
        if not raw_reference:
            return None

        try:
            parsed = urlparse(raw_reference)
        except Exception:
            parsed = None

        candidate_path = (
            parsed.path
            if parsed and (parsed.scheme or parsed.netloc)
            else raw_reference
        )
        normalized_path = unquote(str(candidate_path or "").strip())
        if not normalized_path:
            return None

        posix_name = PurePosixPath(normalized_path.replace("\\", "/")).name
        windows_name = PureWindowsPath(normalized_path).name
        for candidate in (posix_name, windows_name):
            normalized = str(candidate or "").strip()
            if normalized and normalized not in {".", "..", "/", "\\"}:
                return normalized
        return None

    @classmethod
    def _resolve_part_filename(cls, part: dict[str, Any]) -> str | None:
        for key in ("filename", "file_name", "name"):
            value = part.get(key)
            if isinstance(value, str):
                normalized = value.strip()
                if normalized:
                    return normalized

        for key in ("file_url", "url", "reference"):
            derived = cls._extract_filename_from_reference(part.get(key))
            if derived:
                return derived

        for key in ("file_id", "id"):
            value = part.get(key)
            if isinstance(value, str):
                normalized = value.strip()
                if normalized:
                    return normalized
        return None

    @classmethod
    def _is_unsupported_responses_file_media_type(cls, media_type: Any) -> bool:
        normalized_media_type = cls._normalize_file_media_type(media_type)
        return isinstance(normalized_media_type, str) and (
            normalized_media_type.startswith("audio/")
            or normalized_media_type.startswith("video/")
            or normalized_media_type in cls._RESPONSES_UNSUPPORTED_FILE_MEDIA_TYPES
        )

    @staticmethod
    def _first_non_empty_string(*values: Any) -> str | None:
        for value in values:
            if isinstance(value, str):
                normalized = value.strip()
                if normalized:
                    return normalized
        return None

    @classmethod
    def _resolve_inline_data_payload(cls, part: dict[str, Any]) -> str | None:
        return cls._first_non_empty_string(
            part.get("data"),
            part.get("content_base64"),
            part.get("base64"),
            part.get("content"),
        )

    @classmethod
    def _resolve_part_media_type_hint(cls, part: dict[str, Any]) -> str | None:
        return cls._normalize_file_media_type(
            part.get("mime_type")
            or part.get("mime")
            or part.get("content_type")
            or part.get("media_type")
        )

    @classmethod
    def _resolve_inline_data_media_type(cls, part: dict[str, Any]) -> str | None:
        return cls._resolve_part_media_type_hint(part)
