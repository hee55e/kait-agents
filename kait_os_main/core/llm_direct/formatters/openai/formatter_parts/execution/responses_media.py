"""Media and file content-part translation for OpenAI Responses input."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; structural extraction preserves the existing OpenAI formatter wire types

import logging
from typing import Any, TypeAlias

from kait_os_main.core.common.image_media_type import detect_image_media_type_from_base64

_ResponseItem: TypeAlias = dict[str, Any]

logger = logging.getLogger(__name__)


class OpenAIResponsesMediaTranslationMixin:
    """Translate inline data, unsupported media, and file content parts."""

    def _translate_responses_inline_data_part(
        self,
        part: _ResponseItem,
        *,
        buffer,
        normalize_input_images_to_jpeg: bool,
    ) -> None:
        raw_file_data = self._resolve_inline_data_payload(part)
        file_name = self._resolve_part_filename(part)
        parsed_file_media_type = self._normalize_inline_file_data(raw_file_data)[1]
        resolved_media_type = self._resolve_responses_file_media_type(
            mime_type=self._resolve_inline_data_media_type(part),
            filename=file_name,
            parsed_media_type=parsed_file_media_type,
        )
        detected_image_media_type = detect_image_media_type_from_base64(raw_file_data) if raw_file_data else None
        is_image_inline_data = bool(
            (resolved_media_type and resolved_media_type.startswith("image/")) or detected_image_media_type
        )
        # The generic file resolver has no audio extensions, so an audio
        # attachment that carries only a filename hint (.pcm/.mp3/...) resolves
        # to nothing and would be dropped as an invalid file. Resolve audio
        # explicitly before that happens.
        resolved_audio_media_type = (
            None
            if is_image_inline_data
            else self._resolve_responses_audio_media_type(
                mime_type=self._resolve_inline_data_media_type(part) or resolved_media_type,
                filename=file_name,
            )
        )
        history_file_name = self._resolve_historical_attachment_filename(part)
        if buffer.role == "assistant":
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    text_type="output_text",
                    omitted_reason=(
                        "assistant_image_not_replayable_for_openai_responses"
                        if is_image_inline_data
                        else "assistant_attachment_not_replayable_for_openai_responses"
                    ),
                    attachment_type="image" if is_image_inline_data else None,
                    filename=history_file_name,
                    mime_type=resolved_media_type,
                    reference=raw_file_data,
                )
            )
            return

        if is_image_inline_data:
            entry = self._build_responses_input_image_entry(
                image_base64=raw_file_data,
                media_type=resolved_media_type,
                mime_type=resolved_media_type,
                detail=part.get("detail"),
                file_id=part.get("file_id") or part.get("id"),
                normalize_to_jpeg=normalize_input_images_to_jpeg,
            )
            buffer.translated_parts.append(
                entry
                or self._build_historical_attachment_block_part(
                    part=part,
                    text_type="input_text",
                    omitted_reason="invalid_image_reference_for_openai_responses",
                    attachment_type="image",
                    filename=history_file_name,
                    mime_type=resolved_media_type,
                    reference=raw_file_data,
                )
            )
            return

        if resolved_audio_media_type and buffer.role == "user":
            audio_entry = self._build_responses_input_audio_entry(
                file_id=part.get("file_id"),
                audio_data=raw_file_data,
                media_type=resolved_audio_media_type,
                filename=file_name,
                raw_format=part.get("format"),
                sample_rate=part.get("sample_rate"),
            )
            if audio_entry:
                # The audio-understanding contract puts the cache breakpoint on
                # the recording itself, so a follow-up question about the same
                # clip reuses the cached audio prefix instead of re-decoding it.
                buffer.translated_parts.append(
                    self._attach_prompt_cache_breakpoint(audio_entry, part)
                )
                return

        # Video is read by a tool, not by the content part itself, and it is not
        # an ``input_file`` either. Once the uploader has attached a hosted file
        # id, hand the part to the video translator so it becomes an
        # ``input_video_reference`` instead of being demoted to a text block.
        if (
            isinstance(resolved_media_type, str)
            and resolved_media_type.startswith("video/")
        ):
            self._translate_responses_video_part(
                part,
                part_type="video",
                buffer=buffer,
                default_text_type="input_text",
            )
            return

        if self._is_unsupported_responses_file_media_type(resolved_media_type):
            # Audio is a first-class input modality on GPT-6.3 Astra, but it is
            # not an ``input_file``. Route it to ``input_audio`` before the
            # generic file refusal so attachments stop being demoted to text.
            if (
                buffer.role == "user"
                and isinstance(resolved_media_type, str)
                and resolved_media_type.startswith("audio/")
            ):
                audio_entry = self._build_responses_input_audio_entry(
                    file_id=part.get("file_id"),
                    audio_data=raw_file_data,
                    media_type=resolved_media_type,
                    filename=file_name,
                    raw_format=part.get("format"),
                    sample_rate=part.get("sample_rate"),
                )
                if audio_entry:
                    buffer.translated_parts.append(
                        self._attach_prompt_cache_breakpoint(audio_entry, part)
                    )
                    return
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    text_type="input_text",
                    omitted_reason="unsupported_multimodal_format_for_openai_responses",
                    filename=history_file_name,
                    mime_type=resolved_media_type,
                    reference=raw_file_data,
                )
            )
            return

        entry = self._build_responses_input_file_entry(
            file_id=part.get("file_id") or part.get("id"),
            file_data=raw_file_data,
            filename=file_name,
            mime_type=resolved_media_type,
        )
        if entry:
            buffer.translated_parts.append(self._attach_prompt_cache_breakpoint(entry, part))
        else:
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    text_type="input_text",
                    omitted_reason="invalid_file_reference_for_openai_responses",
                    filename=history_file_name,
                    mime_type=resolved_media_type,
                    reference=raw_file_data,
                )
            )

    def _translate_responses_audio_part(
        self,
        part: _ResponseItem,
        *,
        part_type,
        buffer,
        default_text_type: str,
    ) -> None:
        """Translate a UCF audio part into a provider-legal ``input_audio`` item.

        Audio understanding is an input *content part*, not a tool: the model
        receives the recording inline. The wire accepts a Files API ``file_id``
        or an inline data URL; a bare http(s) or runtime path is not fetchable
        here, so those references are preserved as a metadata block instead of
        being sent as a request the provider would reject.
        """
        payload = part.get("audio_url")
        payloads: tuple[_ResponseItem, ...] = ()
        audio_url: str | None = None
        audio_data: str | None = None
        media_type = self._resolve_part_media_type_hint(part)
        if isinstance(payload, dict):
            payloads = (payload,)
            audio_url = self._first_non_empty_string(
                payload.get("url"),
                payload.get("file_url"),
                payload.get("reference"),
            )
            audio_data = self._first_non_empty_string(payload.get("data"))
            media_type = media_type or self._normalize_file_media_type(
                payload.get("mime_type") or payload.get("mime") or payload.get("media_type")
            )
        elif isinstance(payload, str):
            audio_url = payload.strip() or None
        if not audio_url and not audio_data:
            audio_data = self._resolve_inline_data_payload(part)
        if not audio_url:
            audio_url = self._first_non_empty_string(
                part.get("url"),
                part.get("file_url"),
                part.get("reference"),
            )

        history_reference = audio_url
        if buffer.role != "user":
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    payloads=payloads,
                    text_type=default_text_type,
                    omitted_reason="assistant_attachment_not_replayable_for_openai_responses",
                    attachment_type="audio",
                    mime_type=media_type,
                    reference=history_reference,
                )
            )
            return

        entry = self._build_responses_input_audio_entry(
            file_id=part.get("file_id"),
            audio_url=audio_url,
            audio_data=audio_data,
            media_type=media_type,
            filename=self._resolve_part_filename(part),
            raw_format=part.get("format"),
            sample_rate=part.get("sample_rate"),
        )
        if entry:
            buffer.translated_parts.append(
                self._attach_prompt_cache_breakpoint(entry, part)
            )
            return

        buffer.translated_parts.append(
            self._build_historical_attachment_block_part(
                part=part,
                payloads=payloads,
                text_type=default_text_type,
                omitted_reason="unsupported_multimodal_format_for_openai_responses",
                attachment_type="audio",
                mime_type=media_type,
                reference=history_reference,
            )
        )

    def _translate_responses_video_part(
        self,
        part: _ResponseItem,
        *,
        part_type,
        buffer,
        default_text_type: str,
    ) -> None:
        """Translate a hosted ID or registered local reference, never a bare path."""
        payload = part.get("video_url")
        payloads: tuple[_ResponseItem, ...] = ()
        video_reference: str | None = None
        media_type = self._resolve_part_media_type_hint(part)
        if isinstance(payload, dict):
            payloads = (payload,)
            video_reference = self._first_non_empty_string(
                payload.get("url"),
                payload.get("file_url"),
                payload.get("reference"),
            )
            media_type = media_type or self._normalize_file_media_type(
                payload.get("mime_type") or payload.get("mime") or payload.get("media_type")
            )
        elif isinstance(payload, str):
            video_reference = payload.strip() or None
        if not video_reference:
            video_reference = self._first_non_empty_string(
                part.get("url"),
                part.get("file_url"),
                part.get("reference"),
            )

        file_id = self._first_non_empty_string(part.get("file_id"))
        execution = part.get("execution")
        normalized_execution = (
            execution.strip().lower() if isinstance(execution, str) else "server"
        )
        if buffer.role == "user" and file_id and normalized_execution == "server":
            buffer.translated_parts.append(
                {
                    "type": "input_video_reference",
                    "execution": "server",
                    "file_id": file_id,
                }
            )
            return

        if buffer.role == "user" and normalized_execution == "client" and part.get("_registered_video") is True:
            buffer.translated_parts.append({
                "type": "input_video_reference", "execution": "client", "video_id": part["video_id"],
            })
            return

        buffer.translated_parts.append(
            self._build_historical_attachment_block_part(
                part=part,
                payloads=payloads,
                text_type=default_text_type,
                omitted_reason="unsupported_multimodal_format_for_openai_responses",
                attachment_type="video",
                mime_type=media_type,
                reference=video_reference,
            )
        )

    def _translate_unsupported_responses_media_part(
        self,
        part: _ResponseItem,
        *,
        part_type,
        buffer,
        default_text_type: str,
    ) -> None:
        media_payload_key = "audio_url" if part_type in {"audio", "audio_url"} else "video_url"
        media_payload = part.get(media_payload_key)
        payloads: tuple[_ResponseItem, ...] = ()
        media_reference = None
        media_mime_type = self._resolve_part_media_type_hint(part)
        if isinstance(media_payload, dict):
            payloads = (media_payload,)
            media_reference = (
                media_payload.get("url")
                or media_payload.get("data")
                or media_payload.get("file_url")
                or media_payload.get("reference")
            )
            media_mime_type = (
                media_mime_type
                or media_payload.get("mime_type")
                or media_payload.get("mime")
                or media_payload.get("media_type")
            )
        elif isinstance(media_payload, str):
            media_reference = media_payload
        if not media_reference:
            media_reference = (
                part.get("url")
                or part.get("file_url")
                or part.get("reference")
                or part.get("data")
                or part.get("content_base64")
            )
        if not media_mime_type:
            media_mime_type = self._guess_file_media_type_from_reference(media_reference)
        buffer.translated_parts.append(
            self._build_historical_attachment_block_part(
                part=part,
                payloads=payloads,
                text_type=default_text_type,
                omitted_reason="unsupported_multimodal_format_for_openai_responses",
                attachment_type=("audio" if part_type in {"audio", "audio_url"} else "video"),
                mime_type=media_mime_type,
                reference=media_reference,
            )
        )

    def _translate_responses_file_part(
        self,
        part: _ResponseItem,
        *,
        buffer,
    ) -> None:
        file_name = self._resolve_part_filename(part)
        raw_file_url = part.get("file_url") or part.get("url") or part.get("reference")
        raw_file_data = part.get("file_data") or part.get("content_base64") or part.get("data") or part.get("content")
        parsed_file_media_type = self._normalize_inline_file_data(raw_file_data)[1]
        resolved_file_media_type = self._resolve_responses_file_media_type(
            mime_type=self._resolve_part_media_type_hint(part),
            filename=file_name,
            file_url=raw_file_url,
            parsed_media_type=parsed_file_media_type,
        )
        history_file_name = self._resolve_historical_attachment_filename(
            part,
            reference=raw_file_url,
        )
        if buffer.role == "assistant":
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    text_type="output_text",
                    omitted_reason="assistant_attachment_not_replayable_for_openai_responses",
                    filename=history_file_name,
                    mime_type=resolved_file_media_type,
                    reference=raw_file_url,
                )
            )
            return

        if self._is_unsupported_responses_file_media_type(resolved_file_media_type):
            # Audio is never an ``input_file`` on this surface. Route it to
            # ``input_audio`` so a file-shaped audio attachment reaches the model
            # instead of being demoted to a text placeholder.
            if (
                buffer.role == "user"
                and isinstance(resolved_file_media_type, str)
                and resolved_file_media_type.startswith("audio/")
            ):
                audio_entry = self._build_responses_input_audio_entry(
                    file_id=part.get("file_id"),
                    audio_url=raw_file_url,
                    audio_data=raw_file_data,
                    media_type=resolved_file_media_type,
                    filename=file_name,
                    raw_format=part.get("format"),
                    sample_rate=part.get("sample_rate"),
                )
                if audio_entry:
                    buffer.translated_parts.append(
                        self._attach_prompt_cache_breakpoint(audio_entry, part)
                    )
                    return
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    text_type="input_text",
                    omitted_reason="unsupported_multimodal_format_for_openai_responses",
                    filename=history_file_name,
                    mime_type=resolved_file_media_type,
                    reference=raw_file_url,
                )
            )
            return

        entry = self._build_responses_input_file_entry(
            file_id=part.get("file_id") or part.get("id"),
            file_url=raw_file_url,
            file_data=raw_file_data,
            filename=file_name,
            mime_type=self._resolve_part_media_type_hint(part),
            media_type=part.get("media_type"),
        )
        if entry:
            buffer.translated_parts.append(self._attach_prompt_cache_breakpoint(entry, part))
            return

        logger.warning(
            "[OpenAIFormatter] Dropping invalid file part for Responses API (role=%s, filename=%s)",
            buffer.role,
            file_name,
        )
        buffer.translated_parts.append(
            self._build_historical_attachment_block_part(
                part=part,
                text_type="input_text",
                omitted_reason="invalid_file_reference_for_openai_responses",
                filename=history_file_name,
                mime_type=resolved_file_media_type,
                reference=raw_file_url,
            )
        )
