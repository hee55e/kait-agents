"""Responses API ``function_call_output.output`` payload translation."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

from typing import Any

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.image_media_type import detect_image_media_type_from_base64, parse_base64_data_url
from kait_os_main.core.common.tool_result_normalizer import (
    materialize_tool_result_content,
    project_tool_result_for_model_message,
)
from kait_os_main.utils.json_utils import safe_json_dumps, to_json_compatible


class OpenAIResponsesToolOutputMixin:
    """Translate KAIT tool results into the Responses ``function_call_output`` contract.

    ``output`` must be a string or ``array<object>`` of ``input_text`` /
    ``input_image`` / ``input_file`` parts; error sidecars are prepended as
    ``input_text`` so the model can act on them.
    """

    @staticmethod
    def _finalize_tool_output_parts_payload(output_parts: list[dict[str, Any]]) -> Any:
        if not output_parts:
            return ""
        if any(
            isinstance(part, dict)
            and str(part.get("type") or "").strip().lower()
            in {"input_image", "input_file", "input_audio"}
            for part in output_parts
        ):
            return output_parts
        if (
            len(output_parts) == 1
            and str(output_parts[0].get("type") or "").strip().lower() == "input_text"
        ):
            return output_parts[0].get("text", "")
        return output_parts

    @staticmethod
    def _is_responses_output_part_type(part_type: Any) -> bool:
        return isinstance(part_type, str) and part_type.strip().lower() in {
            "input_text",
            "input_image",
            "input_file",
            "input_audio",
        }

    @staticmethod
    def _normalize_to_input_text_part(value: Any) -> dict[str, str]:
        text = (
            value
            if isinstance(value, str)
            else safe_json_dumps(value, ensure_ascii=False)
        )
        return {"type": "input_text", "text": text}

    @staticmethod
    def _extract_responses_tool_output_error_sidecar(
        raw_content: Any,
        message_metadata: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(message_metadata, dict):
            return None
        if isinstance(raw_content, dict) and any(
            key in raw_content
            for key in (
                "error",
                "error_code",
                "invalid_tool_arguments",
                "is_error_fallback",
            )
        ):
            return None

        sidecar: dict[str, Any] = {}
        error_value = message_metadata.get("error")
        error_code = message_metadata.get("error_code")
        if error_value is not None or error_code is not None:
            sidecar["error"] = normalize_error_payload(
                error_value or raw_content, default_code=error_code or None
            )
        invalid_tool_arguments = message_metadata.get("invalid_tool_arguments")
        if isinstance(invalid_tool_arguments, dict) and invalid_tool_arguments:
            # Kept: this is model-actionable (it shows the model which arguments it
            # got wrong so it can retry). `is_error_fallback` is intentionally NOT
            # surfaced — it is an internal projection marker with no model value and
            # no analogue on the other providers' tool-result paths.
            sidecar["invalid_tool_arguments"] = to_json_compatible(
                invalid_tool_arguments
            )
        return sidecar or None

    @classmethod
    def _prepend_responses_tool_output_sidecar(
        cls,
        output_payload: Any,
        sidecar: dict[str, Any] | None,
    ) -> Any:
        if not isinstance(sidecar, dict) or not sidecar:
            return output_payload

        sidecar_part = {
            "type": "input_text",
            "text": safe_json_dumps(to_json_compatible(sidecar), ensure_ascii=False),
        }
        if isinstance(output_payload, str):
            if not output_payload:
                return [sidecar_part]
            return [sidecar_part, {"type": "input_text", "text": output_payload}]
        if isinstance(output_payload, list):
            return [sidecar_part, *output_payload]
        return [sidecar_part, cls._normalize_to_input_text_part(output_payload)]

    def _normalize_responses_output_part(self, part: Any) -> dict[str, Any]:
        if isinstance(part, dict):
            part_type = part.get("type")
            if self._is_responses_output_part_type(part_type):
                normalized_type = str(part_type).strip().lower()
                if normalized_type == "input_text":
                    text_value = part.get("text", "")
                    return self._normalize_to_input_text_part(text_value)
                if normalized_type == "input_image":
                    image_payload = part.get("image_url")
                    image_url = (
                        image_payload.get("url")
                        if isinstance(image_payload, dict)
                        else image_payload
                    )
                    image_base64 = part.get("image_base64")
                    media_type = part.get("media_type")
                    mime_type = part.get("mime_type")
                    detail = part.get("detail")
                    file_id = part.get("file_id")
                    if isinstance(image_payload, dict):
                        image_base64 = image_base64 or image_payload.get("data")
                        media_type = media_type or image_payload.get("media_type")
                        mime_type = mime_type or image_payload.get("mime_type")
                        detail = detail or image_payload.get("detail")
                        file_id = file_id or image_payload.get("file_id")
                    normalized_image = self._build_responses_input_image_entry(
                        image_url=image_url,
                        image_base64=image_base64,
                        media_type=media_type,
                        mime_type=mime_type,
                        detail=detail,
                        file_id=file_id,
                        allow_provider_fetchable_url=False,
                        normalize_to_jpeg=False,
                    )
                    if normalized_image:
                        return normalized_image
                    return self._normalize_to_input_text_part(part)
                if normalized_type == "input_audio":
                    audio_entry = self._build_responses_tool_output_audio_entry(part)
                    if audio_entry:
                        return audio_entry
                    return self._normalize_to_input_text_part(part)
                normalized_file = self._build_responses_input_file_entry(
                    file_id=part.get("file_id") or part.get("id"),
                    file_url=part.get("file_url")
                    or part.get("url")
                    or part.get("reference"),
                    file_data=part.get("file_data")
                    or part.get("content_base64")
                    or part.get("data")
                    or part.get("content"),
                    filename=self._resolve_part_filename(part),
                    mime_type=self._resolve_part_media_type_hint(part),
                    media_type=part.get("media_type"),
                )
                if normalized_file:
                    return normalized_file
                return self._invalid_responses_tool_file(part)
            return self._normalize_to_input_text_part(part)
        if isinstance(part, (str, int, float, bool)):
            return self._normalize_to_input_text_part(part)
        raise ValueError(
            "OpenAI function_call_output list items must be object|string|number|boolean; "
            "automatic serialization is disabled."
        )

    def _ensure_responses_tool_output_contract(
        self, payload: Any
    ) -> str | list[dict[str, Any]]:
        """
        OpenAI Responses `function_call_output.output` 계약:
        - string
        - array<object>
        """
        if isinstance(payload, str):
            return payload
        if isinstance(payload, (int, float, bool)):
            return str(payload)
        if isinstance(payload, dict):
            part_type = payload.get("type")
            if self._is_responses_output_part_type(part_type):
                return [self._normalize_responses_output_part(payload)]
            return [self._normalize_to_input_text_part(payload)]
        if isinstance(payload, list):
            normalized: list[dict[str, Any]] = []
            for item in payload:
                normalized.append(self._normalize_responses_output_part(item))
            return normalized
        raise ValueError(
            f"OpenAI function_call_output content type {type(payload).__name__!r} is not supported; "
            "automatic serialization is disabled."
        )

    def _invalid_responses_tool_file(self, part: dict[str, Any]) -> dict[str, str]:
        # A rejected attachment is not text. Keep its locator, never its bytes.
        reference = part.get("file_url") or part.get("url") or part.get("reference")
        inline = part.get("file_data") or self._resolve_inline_data_payload(part)
        filename = self._resolve_historical_attachment_filename(part, reference=reference)
        mime_type = self._resolve_responses_file_media_type(
            mime_type=self._resolve_part_media_type_hint(part),
            filename=filename,
            file_url=reference,
            parsed_media_type=parse_base64_data_url(inline)[0],
        )
        return self._build_historical_attachment_block_part(
            part=part,
            text_type="input_text",
            omitted_reason=(
                "unsupported_multimodal_format_for_openai_responses"
                if self._is_unsupported_responses_file_media_type(mime_type)
                else "invalid_file_reference_for_openai_responses"
            ),
            filename=filename,
            mime_type=mime_type,
            reference=reference,
        )

    def _build_unsupported_responses_tool_attachment_parts(
        self,
        *,
        part: dict[str, Any],
        mime_type: str | None,
        reference: Any,
        filename: str | None = None,
    ) -> list[dict[str, Any]]:
        historical = self._build_historical_attachment_block_part(
            part=part,
            text_type="input_text",
            omitted_reason="unsupported_multimodal_format_for_openai_responses",
            filename=filename,
            mime_type=mime_type,
            reference=reference,
        )
        if mime_type and mime_type.startswith("video/"):
            return [historical, {
                "type": "input_text",
                "text": (
                    "Video not observed: this Responses tool result contains a reference only. "
                    "No frames, motion, or audio were observed. "
                    "To observe a video on this backend, call assets.perceive with video_window "
                    "(mode=frames or both): it samples up to 30s / 24 frames as images that this "
                    "model can see."
                ),
            }]
        if mime_type and mime_type.startswith("audio/"):
            return [historical, {
                "type": "input_text",
                "text": (
                    "Audio not observed: this Responses tool result contains a reference only. "
                    "No audio was heard. "
                    "Audio perception needs a model that accepts audio input; on a backend that "
                    "does not, this reference cannot be heard. Ask the Owner to attach the audio "
                    "file as a turn attachment (uploaded inline or via the Files API) on an "
                    "audio-capable model, or use a transcript instead."
                ),
            }]
        return [historical]

    def _build_responses_tool_output_audio_entry(
        self, part: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Tool-result audio is an ``input_audio`` content part, not a file.

        Responses accepts audio inside ``function_call_output.output`` as
        ``input_audio`` carrying exactly one of ``file_id`` or a base64
        ``audio_url`` data URL (openai-python 3.73.0, PR #4461). A bare http(s)
        reference is not fetchable on this surface, so it returns None and the
        caller keeps the historical-attachment block.
        """
        payload = part.get("audio_url")
        audio_url: str | None = None
        audio_data: str | None = None
        media_type = self._resolve_part_media_type_hint(part)
        if isinstance(payload, dict):
            audio_url = self._first_non_empty_string(
                payload.get("url"), payload.get("file_url"), payload.get("reference")
            )
            audio_data = self._first_non_empty_string(payload.get("data"))
            media_type = media_type or self._normalize_file_media_type(
                payload.get("mime_type") or payload.get("media_type")
            )
        elif isinstance(payload, str):
            audio_url = payload.strip() or None
        if not audio_data:
            audio_data = self._resolve_inline_data_payload(part)
        if not audio_url:
            audio_url = self._first_non_empty_string(
                part.get("url"), part.get("file_url"), part.get("reference")
            )
        filename = self._resolve_part_filename(part)
        resolved_media_type = self._resolve_responses_audio_media_type(
            mime_type=media_type,
            filename=filename,
        )
        return self._build_responses_input_audio_entry(
            file_id=part.get("file_id"),
            audio_url=audio_url,
            audio_data=audio_data,
            media_type=resolved_media_type,
            filename=filename,
            raw_format=part.get("format"),
            sample_rate=part.get("sample_rate"),
        )

    def _translate_responses_tool_output_parts(
        self, content_list: list[Any]
    ) -> list[dict[str, Any]] | None:
        # Returning None asks the caller to serialize the *whole* list as JSON.
        # Isolate file-bearing results: even an opaque sibling must not resurrect
        # a rejected download as base64 or turn a valid PDF into prompt text.
        def is_file(part: Any) -> bool:
            return isinstance(part, dict) and str(part.get("type") or "").strip().lower() in {
                "file", "input_file", "inline_data",
            }

        if not any(is_file(part) for part in content_list):
            return self._try_translate_responses_tool_parts(content_list)

        output: list[dict[str, Any]] = []
        for part in content_list:
            translated = self._try_translate_responses_tool_parts([part])
            if translated is not None:
                output.extend(translated)
            elif is_file(part):
                output.append(self._invalid_responses_tool_file(part))
            else:
                output.append(self._normalize_to_input_text_part(part))
        return output

    def _try_translate_responses_tool_parts(
        self, content_list: list[Any]
    ) -> list[dict[str, Any]] | None:
        translated_parts: list[dict[str, Any]] = []

        for part in content_list:
            if isinstance(part, str):
                translated_parts.append({"type": "input_text", "text": part})
                continue

            if not isinstance(part, dict):
                return None

            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {ContentPartType.TEXT.value, "text", "input_text"}:
                text_value = part.get("text", "")
                if not isinstance(text_value, str):
                    return None
                translated_parts.append({"type": "input_text", "text": text_value})
                continue

            if part_type in {ContentPartType.IMAGE_URL.value, "image_url"}:
                image_payload = part.get("image_url", {})
                if not isinstance(image_payload, dict):
                    image_payload = {}
                entry = self._build_responses_input_image_entry(
                    image_url=image_payload.get("url"),
                    image_base64=image_payload.get("data"),
                    media_type=image_payload.get("media_type"),
                    mime_type=image_payload.get("mime_type"),
                    detail=image_payload.get("detail"),
                    file_id=image_payload.get("file_id"),
                    allow_provider_fetchable_url=False,
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            if part_type == ContentPartType.IMAGE.value:
                source = part.get("source", {})
                if not isinstance(source, dict):
                    source = {}
                entry = self._build_responses_input_image_entry(
                    image_url=source.get("url"),
                    image_base64=(
                        source.get("data") if source.get("type") == "base64" else None
                    ),
                    media_type=source.get("media_type"),
                    detail=source.get("detail") or part.get("detail"),
                    file_id=source.get("file_id") or part.get("file_id"),
                    allow_provider_fetchable_url=False,
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            if part_type == "input_image":
                entry = self._build_responses_input_image_entry(
                    image_url=part.get("image_url"),
                    image_base64=part.get("image_base64"),
                    media_type=part.get("media_type"),
                    mime_type=part.get("mime_type"),
                    detail=part.get("detail"),
                    file_id=part.get("file_id"),
                    allow_provider_fetchable_url=False,
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            if part_type in {ContentPartType.AUDIO.value, "audio_url", "input_audio"}:
                entry = self._build_responses_tool_output_audio_entry(part)
                if entry:
                    translated_parts.append(entry)
                    continue
                translated_parts.extend(
                    self._build_unsupported_responses_tool_attachment_parts(
                        part=part,
                        mime_type=self._resolve_responses_audio_media_type(
                            mime_type=self._resolve_part_media_type_hint(part),
                            filename=self._resolve_part_filename(part),
                        ),
                        reference=part.get("audio_url") or part.get("url") or part.get("reference"),
                        filename=self._resolve_part_filename(part),
                    )
                )
                continue

            if part_type == "inline_data":
                raw_file_data = self._resolve_inline_data_payload(part)
                file_name = self._resolve_part_filename(part)
                parsed_file_media_type = self._normalize_inline_file_data(
                    raw_file_data
                )[1]
                resolved_media_type = self._resolve_responses_file_media_type(
                    mime_type=self._resolve_inline_data_media_type(part),
                    filename=file_name,
                    parsed_media_type=parsed_file_media_type,
                )
                detected_image_media_type = (
                    detect_image_media_type_from_base64(raw_file_data)
                    if raw_file_data
                    else None
                )

                if (
                    (resolved_media_type and resolved_media_type.startswith("image/"))
                    or detected_image_media_type
                ):
                    entry = self._build_responses_input_image_entry(
                        image_base64=raw_file_data,
                        media_type=resolved_media_type,
                        mime_type=resolved_media_type,
                        detail=part.get("detail"),
                        file_id=part.get("file_id") or part.get("id"),
                    )
                    if not entry:
                        return None
                    translated_parts.append(entry)
                    continue

                if isinstance(resolved_media_type, str) and resolved_media_type.startswith("audio/"):
                    audio_entry = self._build_responses_input_audio_entry(
                        file_id=part.get("file_id"),
                        audio_data=raw_file_data,
                        media_type=resolved_media_type,
                        filename=file_name,
                        raw_format=part.get("format"),
                        sample_rate=part.get("sample_rate"),
                    )
                    if audio_entry:
                        translated_parts.append(audio_entry)
                        continue
                if self._is_unsupported_responses_file_media_type(resolved_media_type):
                    translated_parts.extend(self._build_unsupported_responses_tool_attachment_parts(
                        part=part, mime_type=resolved_media_type, reference=raw_file_data,
                    ))
                    continue

                entry = self._build_responses_input_file_entry(
                    file_id=part.get("file_id") or part.get("id"),
                    file_data=raw_file_data,
                    filename=file_name,
                    mime_type=resolved_media_type,
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            if part_type == "input_file":
                file_name = (
                    part.get("filename")
                    if isinstance(part.get("filename"), str)
                    else None
                )
                raw_file_url = part.get("file_url")
                raw_file_data = part.get("file_data")
                parsed_file_media_type = self._normalize_inline_file_data(
                    raw_file_data
                )[1]
                resolved_file_media_type = self._resolve_responses_file_media_type(
                    mime_type=self._resolve_part_media_type_hint(part),
                    filename=file_name,
                    file_url=part.get("file_url"),
                    parsed_media_type=parsed_file_media_type,
                )
                if isinstance(resolved_file_media_type, str) and resolved_file_media_type.startswith("audio/"):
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
                        translated_parts.append(audio_entry)
                        continue
                if self._is_unsupported_responses_file_media_type(
                    resolved_file_media_type
                ):
                    translated_parts.extend(self._build_unsupported_responses_tool_attachment_parts(
                        part=part, mime_type=resolved_file_media_type, filename=file_name, reference=raw_file_url,
                    ))
                    continue
                entry = self._build_responses_input_file_entry(
                    file_id=part.get("file_id"),
                    file_url=part.get("file_url"),
                    file_data=raw_file_data,
                    filename=file_name,
                    mime_type=self._resolve_part_media_type_hint(part),
                    media_type=part.get("media_type"),
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            if part_type in {ContentPartType.FILE.value, "file"}:
                file_name = self._resolve_part_filename(part)
                raw_file_url = (
                    part.get("file_url") or part.get("url") or part.get("reference")
                )
                history_file_name = self._resolve_historical_attachment_filename(
                    part, reference=raw_file_url
                )
                raw_file_data = (
                    part.get("file_data")
                    or part.get("content_base64")
                    or part.get("data")
                    or part.get("content")
                )
                parsed_file_media_type = self._normalize_inline_file_data(
                    raw_file_data
                )[1]
                resolved_file_media_type = self._resolve_responses_file_media_type(
                    mime_type=self._resolve_part_media_type_hint(part),
                    filename=file_name,
                    file_url=raw_file_url,
                    parsed_media_type=parsed_file_media_type,
                )
                if isinstance(resolved_file_media_type, str) and resolved_file_media_type.startswith("audio/"):
                    audio_entry = self._build_responses_input_audio_entry(
                        file_id=part.get("file_id") or part.get("id"),
                        audio_url=raw_file_url,
                        audio_data=raw_file_data,
                        media_type=resolved_file_media_type,
                        filename=file_name,
                        raw_format=part.get("format"),
                        sample_rate=part.get("sample_rate"),
                    )
                    if audio_entry:
                        translated_parts.append(audio_entry)
                        continue
                if self._is_unsupported_responses_file_media_type(
                    resolved_file_media_type
                ):
                    translated_parts.extend(self._build_unsupported_responses_tool_attachment_parts(
                        part=part, mime_type=resolved_file_media_type, filename=history_file_name, reference=raw_file_url,
                    ))
                    continue
                entry = self._build_responses_input_file_entry(
                    file_id=part.get("file_id") or part.get("id"),
                    file_url=raw_file_url,
                    file_data=raw_file_data,
                    filename=file_name,
                    mime_type=self._resolve_part_media_type_hint(part),
                    media_type=part.get("media_type"),
                )
                if not entry:
                    return None
                translated_parts.append(entry)
                continue

            # dict 파트지만 type이 없는 경우 text 필드가 있으면 텍스트로만 승격
            if not part_type and isinstance(part.get("text"), str):
                translated_parts.append(
                    {"type": "input_text", "text": part.get("text", "")}
                )
                continue

            return None

        return translated_parts

    @classmethod
    def _tool_output_payload_requires_provider_raw_content(cls, value: Any) -> bool:
        if isinstance(value, dict):
            value_type = str(value.get("type") or "").strip().lower()
            if value_type in {
                ContentPartType.IMAGE.value,
                ContentPartType.IMAGE_URL.value,
                ContentPartType.FILE.value,
                "image",
                "image_url",
                "inline_data",
                "input_image",
                "input_file",
                "file",
                "audio",
                "audio_url",
            }:
                return True
            return any(
                cls._tool_output_payload_requires_provider_raw_content(item)
                for item in value.values()
            )
        if isinstance(value, list):
            return any(
                cls._tool_output_payload_requires_provider_raw_content(item)
                for item in value
            )
        return False

    def _build_responses_tool_output_payload(
        self,
        raw_content: Any,
        *,
        message_metadata: dict[str, Any] | None = None,
    ) -> Any:
        return self._build_responses_tool_output_payload_internal(
            raw_content,
            message_metadata=message_metadata,
        )

    def _build_responses_tool_output_payload_internal(
        self,
        raw_content: Any,
        *,
        message_metadata: dict[str, Any] | None = None,
    ) -> Any:
        if self._tool_output_payload_requires_provider_raw_content(raw_content):
            raw_content = project_tool_result_for_model_message(raw_content)

        sidecar = self._extract_responses_tool_output_error_sidecar(
            raw_content, message_metadata
        )

        def _finalize(payload: Any) -> Any:
            normalized_payload = self._ensure_responses_tool_output_contract(payload)
            return self._prepend_responses_tool_output_sidecar(
                normalized_payload, sidecar
            )

        if raw_content is None:
            return _finalize("")
        if isinstance(raw_content, (str, int, float, bool)):
            if isinstance(raw_content, str):
                materialized_content = materialize_tool_result_content(raw_content)
                if not isinstance(materialized_content, str):
                    return self._build_responses_tool_output_payload(
                        materialized_content,
                        message_metadata=message_metadata,
                    )
                raw_content = materialized_content
            return _finalize(raw_content)

        if isinstance(raw_content, dict):
            lifted_tool_content = materialize_tool_result_content(raw_content)
            if isinstance(lifted_tool_content, list):
                translated = self._translate_responses_tool_output_parts(
                    lifted_tool_content
                )
                if translated is not None:
                    return _finalize(
                        self._finalize_tool_output_parts_payload(translated)
                    )

            structured_content = (
                lifted_tool_content if isinstance(lifted_tool_content, dict) else raw_content
            )

            embedded = structured_content.get("content")
            if isinstance(embedded, list):
                translated = self._translate_responses_tool_output_parts(embedded)
                if translated is not None:
                    structured_sidecar = {
                        k: v for k, v in structured_content.items() if k != "content"
                    }
                    payload = self._finalize_tool_output_parts_payload(translated)
                    if structured_sidecar:
                        payload = self._prepend_responses_tool_output_sidecar(
                            payload,
                            structured_sidecar,
                        )
                    return _finalize(
                        payload
                    )

            translated = self._translate_responses_tool_output_parts([structured_content])
            if translated is not None:
                return _finalize(self._finalize_tool_output_parts_payload(translated))
            return self._prepend_responses_tool_output_sidecar(
                safe_json_dumps(structured_content, ensure_ascii=False), sidecar
            )

        if isinstance(raw_content, list):
            translated = self._translate_responses_tool_output_parts(raw_content)
            if translated is not None:
                return _finalize(self._finalize_tool_output_parts_payload(translated))
            return self._prepend_responses_tool_output_sidecar(
                safe_json_dumps(raw_content, ensure_ascii=False), sidecar
            )

        return _finalize(raw_content)
