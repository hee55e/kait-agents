"""Responses API ``input_image`` / ``input_file`` entry construction."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

import logging
from typing import Any

logger = logging.getLogger(__name__)


class OpenAIResponsesInputEntryMixin:
    """Build provider-legal Responses input entries and cache breakpoints."""

    _RESPONSES_SUPPORTED_IMAGE_DETAIL_LEVELS = frozenset(
        {"low", "high", "original", "auto"}
    )

    # ``input_audio`` is in this set on purpose: the audio-understanding
    # contract attaches ``prompt_cache_breakpoint`` to the recording itself so a
    # follow-up question about the same clip reuses the cached audio prefix.
    # Leaving it out silently dropped the marker on exactly the block that costs
    # the most to re-send.
    _PROMPT_CACHE_BREAKPOINT_SUPPORTED_TYPES = frozenset(
        {"input_text", "input_image", "input_file", "input_audio"}
    )

    # Audio understanding contract: one inline audio payload may be at most
    # 50 MiB including its data-URL prefix and base64 expansion.
    _RESPONSES_MAX_INLINE_AUDIO_BYTES = 50 * 1024 * 1024

    def _audio_prompt_cache_breakpoint(self) -> dict[str, str] | None:
        """The breakpoint an audio item gets when the request runs in explicit mode.

        The audio-understanding contract caches repeated questions about one
        recording by marking the audio item itself. In ``explicit`` mode the
        service caches only what is marked, so an audio item without a marker is
        re-decoded on every follow-up question. The marker is produced only when
        the operator actually configured explicit mode: in ``implicit`` mode the
        automatic breakpoint on the latest message already spends one of the
        four write slots, and an extra marker would consume another.
        """
        from kait_os_main.core.llm_direct.providers.openai.compatibility import (
            OpenAICompatibility,
        )

        options = OpenAICompatibility._resolve_prompt_cache_options(self._provider_config)
        if not isinstance(options, dict) or options.get("mode") != "explicit":
            return None
        return {"mode": "explicit"}

    def _with_audio_prompt_cache_breakpoint(
        self, entry: dict[str, Any], source_part: Any = None
    ) -> dict[str, Any]:
        """Give an audio entry its explicit-mode marker unless the part set one.

        A part that supplied its own marker keeps it (the caller applies it
        through ``_attach_prompt_cache_breakpoint``). A part that asked for an
        invalid marker is left without one here too: the operator's explicit
        configuration should not silently override a request the caller made.
        """
        if not isinstance(entry, dict) or "prompt_cache_breakpoint" in entry:
            return entry
        if isinstance(source_part, dict) and source_part.get("prompt_cache_breakpoint") is not None:
            return entry
        default = self._audio_prompt_cache_breakpoint()
        if default:
            entry["prompt_cache_breakpoint"] = default
        return entry

    def _build_responses_input_audio_entry(
        self,
        *,
        file_id: Any = None,
        audio_url: Any = None,
        audio_data: Any = None,
        media_type: Any = None,
        filename: Any = None,
        raw_format: Any = None,
        sample_rate: Any = None,
    ) -> dict[str, Any] | None:
        """Build a provider-legal ``input_audio`` content part.

        The wire accepts exactly two shapes: an uploaded ``file_id``, or an
        inline data URL plus a ``format`` object for raw PCM. A plain http(s)
        URL is not fetchable on this surface, so it is refused here instead of
        producing a 400 at the provider.

        Inline bytes win over ``file_id`` when both are present: KAIT has no
        Files API upload path yet, so a data URL is the only reference this
        transport can verify, while a bare id may be a local attachment id the
        provider cannot resolve.
        """
        normalized_file_id = file_id.strip() if isinstance(file_id, str) else ""

        inline_source = audio_data
        if not isinstance(inline_source, str) or not inline_source.strip():
            inline_source = audio_url
        if not isinstance(inline_source, str) or not inline_source.strip():
            if normalized_file_id:
                return {"type": "input_audio", "file_id": normalized_file_id}
            return None
        candidate_source = inline_source.strip()
        if not candidate_source.startswith("data:"):
            if self._is_http_url(candidate_source) or candidate_source.startswith(("/", "\\")):
                # A URL or runtime path is not fetchable on this surface; only an
                # uploaded file id can address it.
                if normalized_file_id:
                    return {"type": "input_audio", "file_id": normalized_file_id}
                logger.warning(
                    "[OpenAIFormatter] Dropping audio part with non-inline reference %r; "
                    "input_audio accepts file_id or a data URL only",
                    candidate_source,
                )
                return None
            # Bare base64 payload (no data-URL prefix) is a real ingestion
            # shape: attachments arrive as raw base64 plus a mime hint.
            candidate_source = f"data:;base64,{candidate_source}"

        # A data URL carries its own media type. Read it before resolving so raw
        # PCM (which needs a format object) is not refused for a missing hint.
        normalized_payload, parsed_media_type = self._normalize_inline_file_data(
            candidate_source
        )
        if not normalized_payload:
            logger.warning(
                "[OpenAIFormatter] Dropping audio part with invalid base64 payload"
            )
            return None

        resolved_media_type = self._resolve_responses_audio_media_type(
            mime_type=parsed_media_type or media_type,
            filename=filename if isinstance(filename, str) else None,
            reference=(
                audio_url
                if isinstance(audio_url, str) and not audio_url.strip().startswith("data:")
                else None
            ),
        )
        if not resolved_media_type:
            logger.warning(
                "[OpenAIFormatter] Dropping audio part with unresolved media_type (filename=%s)",
                filename,
            )
            return None

        if resolved_media_type not in self._RESPONSES_SUPPORTED_AUDIO_MEDIA_TYPES:
            logger.warning(
                "[OpenAIFormatter] Dropping audio part with unsupported media_type: %s",
                resolved_media_type,
            )
            return None

        # The normalizer already returned base64. Count its ASCII prefix once.
        prefix = f"data:{resolved_media_type};base64,"
        encoded_bytes = len(prefix) + len(normalized_payload)
        if encoded_bytes > self._RESPONSES_MAX_INLINE_AUDIO_BYTES:
            logger.warning(
                "[OpenAIFormatter] Dropping audio part over the 50 MiB inline limit (%d bytes encoded)",
                encoded_bytes,
            )
            return None

        entry: dict[str, Any] = {
            "type": "input_audio",
            "audio_url": prefix + normalized_payload,
        }
        resolved_format = self._resolve_responses_audio_format(
            media_type=resolved_media_type,
            raw_format=raw_format,
            sample_rate=sample_rate,
        )
        if resolved_format:
            entry["format"] = resolved_format
        return entry
    def _build_responses_input_image_entry(
        self,
        *,
        image_url: Any = None,
        image_base64: Any = None,
        media_type: Any = None,
        mime_type: Any = None,
        detail: Any = None,
        file_id: Any = None,
        allow_provider_fetchable_url: bool = True,
        normalize_to_jpeg: bool = False,
    ) -> dict[str, Any] | None:
        entry: dict[str, Any] = {
            "type": "input_image",
            "detail": self._resolve_responses_image_detail(detail),
        }

        normalized_url: str | None = None
        if isinstance(image_url, str):
            candidate_url = image_url.strip()
            if candidate_url:
                if candidate_url.startswith("data:"):
                    normalized_image = self._prepare_provider_image_payload(
                        candidate_url,
                        normalize_to_jpeg=normalize_to_jpeg,
                    )
                    if normalized_image:
                        normalized_payload, resolved_media_type = normalized_image
                        normalized_url = (
                            f"data:{resolved_media_type};base64,{normalized_payload}"
                        )
                elif allow_provider_fetchable_url and self._is_provider_fetchable_http_url(candidate_url):
                    normalized_url = candidate_url
        if normalized_url:
            entry["image_url"] = normalized_url
            return entry

        if isinstance(file_id, str):
            normalized_file_id = file_id.strip()
            if normalized_file_id:
                entry["file_id"] = normalized_file_id
                return entry

        if not isinstance(image_base64, str) or not image_base64.strip():
            return None

        normalized_base64 = image_base64.strip()
        declared_media_type = media_type or mime_type
        provider_value = normalized_base64
        if not normalized_base64.startswith("data:") and isinstance(declared_media_type, str) and declared_media_type.strip():
            provider_value = f"data:{declared_media_type.strip()};base64,{normalized_base64}"
        normalized_image = self._prepare_provider_image_payload(
            provider_value,
            normalize_to_jpeg=normalize_to_jpeg,
        )
        if not normalized_image:
            return None
        normalized_base64, resolved_media_type = normalized_image

        entry["image_url"] = f"data:{resolved_media_type};base64,{normalized_base64}"
        return entry

    def _resolve_responses_image_detail(self, explicit_detail: Any = None) -> str:
        if isinstance(explicit_detail, str):
            normalized = explicit_detail.strip().lower()
            if normalized in self._RESPONSES_SUPPORTED_IMAGE_DETAIL_LEVELS:
                return normalized

        cfg = self._provider_config
        raw_nested = cfg.get("config")
        nested = raw_nested if isinstance(raw_nested, dict) else {}
        for candidate in (nested.get("detail"), cfg.get("detail")):
            if isinstance(candidate, str):
                normalized = candidate.strip().lower()
                if normalized in self._RESPONSES_SUPPORTED_IMAGE_DETAIL_LEVELS:
                    return normalized

        return "auto"

    def _build_responses_input_file_entry(
        self,
        *,
        file_id: Any = None,
        file_url: Any = None,
        file_data: Any = None,
        filename: Any = None,
        mime_type: Any = None,
        media_type: Any = None,
    ) -> dict[str, Any] | None:
        entry: dict[str, Any] = {"type": "input_file"}

        normalized_file_url: str | None = None
        if isinstance(file_url, str):
            candidate_file_url = file_url.strip()
            if candidate_file_url:
                normalized_file_url = candidate_file_url

        normalized_filename: str | None = None
        if isinstance(filename, str):
            candidate_filename = filename.strip()
            if candidate_filename:
                normalized_filename = candidate_filename
        if not normalized_filename and normalized_file_url:
            normalized_filename = self._extract_filename_from_reference(
                normalized_file_url
            )

        normalized_file_data, parsed_file_media_type = self._normalize_inline_file_data(
            file_data
        )
        if (
            isinstance(file_data, str)
            and file_data.strip()
            and not normalized_file_data
        ):
            logger.warning(
                "[OpenAIFormatter] Dropping invalid file_data payload for Responses API"
            )

        resolved_file_media_type = self._resolve_responses_file_media_type(
            mime_type=mime_type or media_type,
            filename=normalized_filename,
            file_url=normalized_file_url,
            parsed_media_type=parsed_file_media_type,
        )
        if self._is_unsupported_responses_file_media_type(resolved_file_media_type):
            logger.warning(
                "[OpenAIFormatter] Dropping unsupported Responses API input_file media_type: %s",
                resolved_file_media_type,
            )
            return None

        if isinstance(file_id, str):
            candidate_file_id = file_id.strip()
            if candidate_file_id:
                entry["file_id"] = candidate_file_id
                if normalized_filename:
                    entry["filename"] = normalized_filename
                return entry

        if normalized_file_data:
            if not normalized_filename:
                return None
            if (
                not resolved_file_media_type
                or resolved_file_media_type == "application/octet-stream"
            ):
                logger.warning(
                    "[OpenAIFormatter] Dropping provider-bound inline file with unresolved media_type: filename=%s",
                    normalized_filename,
                )
            else:
                entry["file_data"] = (
                    f"data:{resolved_file_media_type};base64,{normalized_file_data}"
                )
                entry["filename"] = normalized_filename
                return entry

        if normalized_file_url and self._is_http_url(normalized_file_url):
            entry["file_url"] = normalized_file_url
            if normalized_filename:
                entry["filename"] = normalized_filename
            return entry

        return None

    @staticmethod
    def _normalize_prompt_cache_breakpoint(raw_breakpoint: Any) -> dict[str, str] | None:
        """GPT-5.6 explicit prompt cache breakpoint 계약: mode=explicit만 유효."""
        if not isinstance(raw_breakpoint, dict):
            return None
        mode = raw_breakpoint.get("mode")
        if isinstance(mode, str) and mode.strip().lower() == "explicit":
            return {"mode": "explicit"}
        logger.warning(
            "[OpenAIFormatter] Dropping invalid prompt_cache_breakpoint.mode=%s (only 'explicit' is valid)",
            mode,
        )
        return None

    def _attach_prompt_cache_breakpoint(
        self, entry: Any, source_part: Any
    ) -> Any:
        """소스 part의 prompt_cache_breakpoint를 지원 대상 block에만 부착한다.

        Responses API는 input_text/input_image/input_file block에서만 breakpoint를
        허용하고, 그 외 block의 marker는 400을 반환한다. 미지원 대상은 warning과
        함께 marker를 제거해 요청 거부를 방지한다.
        """
        if not isinstance(entry, dict) or not isinstance(source_part, dict):
            return entry
        if entry.get("type") == "input_audio":
            # One choke point for every audio item: explicit mode marks the
            # recording when the part itself did not.
            entry = self._with_audio_prompt_cache_breakpoint(entry, source_part)
        raw_breakpoint = source_part.get("prompt_cache_breakpoint")
        if raw_breakpoint is None:
            return entry
        normalized_breakpoint = self._normalize_prompt_cache_breakpoint(raw_breakpoint)
        if not normalized_breakpoint:
            return entry
        if entry.get("type") not in self._PROMPT_CACHE_BREAKPOINT_SUPPORTED_TYPES:
            logger.warning(
                "[OpenAIFormatter] Dropping prompt_cache_breakpoint on unsupported block type %s",
                entry.get("type"),
            )
            return entry
        entry["prompt_cache_breakpoint"] = normalized_breakpoint
        return entry
