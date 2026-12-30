"""Per-message content-part translation for OpenAI Responses input."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; structural extraction preserves the existing OpenAI formatter wire types

import logging
from typing import Any, TypeAlias

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.llm_direct.providers.openai.persistent_reasoning import (
    PERSISTENT_DIRECT_INPUT_TYPES,
    normalize_direct_input_item,
)
from kait_os_main.utils.json_utils import clone_json_value

from .responses_media import OpenAIResponsesMediaTranslationMixin

logger = logging.getLogger(__name__)

_ResponseItem: TypeAlias = dict[str, Any]
_DIRECT_RESPONSES_INPUT_TYPES = {
    "mcp_approval_response",
    "shell_call_output",
    "computer_call_output",
    "tool_search_output",
    "apply_patch_call_output",
    "code_interpreter_call",
    "program",
    "compaction",
    "image_generation_call",
    "web_search_call",
    "multi_agent_call",
    "multi_agent_call_output",
    "agent_message",
    *PERSISTENT_DIRECT_INPUT_TYPES,
}
_IMAGE_PART_TYPES = {
    ContentPartType.IMAGE_URL.value,
    "image_url",
    ContentPartType.IMAGE.value,
    "input_image",
}
_FILE_PART_TYPES = {ContentPartType.FILE.value, "file", "input_file"}
_AUDIO_PART_TYPES = {ContentPartType.AUDIO.value, "audio", "audio_url", "input_audio"}
_VIDEO_PART_TYPES = {ContentPartType.VIDEO.value, "video", "video_url", "input_video_reference"}


class _ResponsesMessageBuffer:
    """Keep message parts and direct replay items in their original order."""

    def __init__(self, converted: list[_ResponseItem], role: Any) -> None:
        self.converted = converted
        self.role = role
        self.translated_parts: list[_ResponseItem] = []
        self.replay_fields: _ResponseItem = {}
        self.emitted_direct_input_item = False

    def build_message_item(self) -> _ResponseItem:
        message_item: _ResponseItem = {
            "role": self.role,
            "content": self.translated_parts,
        }
        if self.role == "assistant" and self.replay_fields:
            message_item.update(self.replay_fields)
        return message_item

    def flush(self) -> None:
        if not self.translated_parts:
            return
        self.converted.append(self.build_message_item())
        self.translated_parts = []
        self.replay_fields.clear()
        self.emitted_direct_input_item = True

    def append_direct(self, item: _ResponseItem) -> None:
        self.flush()
        self.converted.append(item)
        self.emitted_direct_input_item = True


class OpenAIResponsesContentTranslationMixin(OpenAIResponsesMediaTranslationMixin):
    """Translate one chat message's content parts without owning message order."""

    def _translate_responses_content_parts(
        self,
        content_list: list,
        *,
        buffer: _ResponsesMessageBuffer,
        generated_image_history_carryover_policy: str,
        pending_image_generation_input_images: list[_ResponseItem],
        native_image_generation_call_ids: set[str],
        normalize_input_images_to_jpeg: bool,
    ) -> None:
        default_text_type = "output_text" if buffer.role == "assistant" else "input_text"
        for part in content_list:
            if not isinstance(part, dict):
                if not isinstance(part, str):
                    raise ValueError(
                        f"OpenAI Responses content part must be dict|string (role={buffer.role}); "
                        "automatic serialization is disabled."
                    )
                buffer.translated_parts.append({"type": default_text_type, "text": part})
                continue

            part_type = part.get("type")
            self._raise_for_unsupported_legacy_local_shell(part_type)
            if buffer.role == "assistant":
                buffer.replay_fields.update(self._extract_responses_message_replay_fields(part))

            if part_type == ContentPartType.TEXT.value or part_type == "text":
                text_type = "output_text" if buffer.role == "assistant" else "input_text"
                text_item = {"type": text_type, "text": part.get("text", "")}
                # Parsed assistant output carries source references here. Stateless
                # Responses replay must not silently turn cited evidence into bare
                # text; user input_text does not accept output annotations.
                if buffer.role == "assistant" and isinstance(part.get("annotations"), list):
                    text_item["annotations"] = clone_json_value(part["annotations"])
                buffer.translated_parts.append(
                    self._attach_prompt_cache_breakpoint(text_item, part)
                )
                continue

            if part_type == "thinking":
                if buffer.role == "assistant":
                    reasoning_item = self._build_responses_reasoning_input_item_from_thinking_part(part)
                    if reasoning_item is not None:
                        buffer.append_direct(reasoning_item)
                        continue
                logger.debug(
                    "[OpenAIFormatter] Dropping unsupported thinking part for Responses input replay (role=%s)",
                    buffer.role,
                )
                continue

            if part_type in _IMAGE_PART_TYPES:
                self._translate_responses_image_part(
                    part,
                    part_type=part_type,
                    buffer=buffer,
                    generated_image_history_carryover_policy=(generated_image_history_carryover_policy),
                    pending_image_generation_input_images=(pending_image_generation_input_images),
                    normalize_input_images_to_jpeg=(normalize_input_images_to_jpeg),
                )
                continue

            if part_type in {"output_text", "input_text", "summary_text"}:
                buffer.translated_parts.append(part)
                continue

            if part_type in {ContentPartType.TOOL_USE.value, "tool_use"}:
                if buffer.role == "assistant":
                    continue
                raise ValueError(
                    "OpenAI Responses tool_use content parts are only valid on assistant messages; "
                    "automatic serialization is disabled."
                )

            if part_type == "inline_data":
                self._translate_responses_inline_data_part(
                    part,
                    buffer=buffer,
                    normalize_input_images_to_jpeg=normalize_input_images_to_jpeg,
                )
                continue

            if part_type in _AUDIO_PART_TYPES:
                self._translate_responses_audio_part(
                    part,
                    part_type=part_type,
                    buffer=buffer,
                    default_text_type=default_text_type,
                )
                continue

            if part_type in _VIDEO_PART_TYPES:
                self._translate_responses_video_part(
                    part,
                    part_type=part_type,
                    buffer=buffer,
                    default_text_type=default_text_type,
                )
                continue

            if part_type in _FILE_PART_TYPES:
                self._translate_responses_file_part(part, buffer=buffer)
                continue

            if part_type in _DIRECT_RESPONSES_INPUT_TYPES:
                direct_item = self._normalize_direct_responses_input_item(
                    part,
                    context="content part",
                )
                if part_type == "image_generation_call":
                    self._record_image_generation_item_id(
                        direct_item,
                        native_image_generation_call_ids,
                    )
                buffer.append_direct(direct_item)
                continue

            fallback = part.get("text")
            if not isinstance(fallback, str):
                raise ValueError(
                    f"Unsupported OpenAI Responses content part type: {part_type!r}. "
                    "automatic serialization is disabled."
                )
            buffer.translated_parts.append({"type": default_text_type, "text": fallback})

    def _translate_responses_image_part(
        self,
        part: _ResponseItem,
        *,
        part_type,
        buffer: _ResponsesMessageBuffer,
        generated_image_history_carryover_policy: str,
        pending_image_generation_input_images: list[_ResponseItem],
        normalize_input_images_to_jpeg: bool,
    ) -> None:
        if part_type in {ContentPartType.IMAGE_URL.value, "image_url"}:
            payload = part.get("image_url", {})
            if not isinstance(payload, dict):
                payload = {}
            entry_kwargs = {
                "image_url": payload.get("url"),
                "image_base64": payload.get("data"),
                "media_type": payload.get("media_type"),
                "mime_type": payload.get("mime_type"),
                "detail": payload.get("detail") or part.get("detail"),
                "file_id": payload.get("file_id"),
            }
            queued_log = "[OpenAIFormatter] Queued assistant generated image_url as next user input_image fallback."
            invalid_log = "[OpenAIFormatter] Dropping invalid image_url part for Responses API (role=%s)"
            payloads = (payload,)
            mime_type = payload.get("mime_type") or payload.get("media_type")
            reference = payload.get("url") or payload.get("data")
        elif part_type == ContentPartType.IMAGE.value:
            payload = part.get("source", {})
            if not isinstance(payload, dict):
                payload = {}
            entry_kwargs = {
                "image_url": payload.get("url"),
                "image_base64": (payload.get("data") if payload.get("type") == "base64" else None),
                "media_type": payload.get("media_type"),
                "detail": payload.get("detail") or part.get("detail"),
                "file_id": payload.get("file_id") or part.get("file_id"),
            }
            queued_log = "[OpenAIFormatter] Queued assistant generated image as next user input_image fallback."
            invalid_log = "[OpenAIFormatter] Dropping invalid image source for Responses API (role=%s)"
            payloads = (payload,)
            mime_type = payload.get("mime_type") or payload.get("media_type")
            reference = payload.get("url") or payload.get("data")
        else:
            payload = part
            entry_kwargs = {
                "image_url": part.get("image_url"),
                "image_base64": part.get("image_base64"),
                "media_type": part.get("media_type"),
                "mime_type": part.get("mime_type"),
                "detail": part.get("detail"),
                "file_id": part.get("file_id"),
            }
            queued_log = "[OpenAIFormatter] Queued assistant input_image as next user input_image fallback."
            invalid_log = "[OpenAIFormatter] Dropping invalid input_image part for Responses API (role=%s)"
            payloads = ()
            mime_type = part.get("mime_type") or part.get("media_type")
            reference = part.get("image_url") or part.get("image_base64")

        if buffer.role == "assistant":
            if generated_image_history_carryover_policy != "never" and self._is_promotable_generated_image_history_part(
                part
            ):
                entry = self._build_responses_input_image_entry(
                    **entry_kwargs,
                    normalize_to_jpeg=normalize_input_images_to_jpeg,
                )
                if entry:
                    pending_image_generation_input_images[:] = [entry]
                    logger.debug(queued_log)
                    return
            if part_type != "input_image":
                logger.debug("[OpenAI] Skipping image in assistant message (Responses API limitation)")
            buffer.translated_parts.append(
                self._build_historical_attachment_block_part(
                    part=part,
                    payloads=payloads,
                    text_type="output_text",
                    omitted_reason="assistant_image_not_replayable_for_openai_responses",
                    attachment_type="image",
                    mime_type=mime_type,
                    reference=reference,
                )
            )
            return

        entry = self._build_responses_input_image_entry(
            **entry_kwargs,
            normalize_to_jpeg=normalize_input_images_to_jpeg,
        )
        if entry:
            buffer.translated_parts.append(self._attach_prompt_cache_breakpoint(entry, part))
            return

        logger.warning(invalid_log, buffer.role)
        buffer.translated_parts.append(
            self._build_historical_attachment_block_part(
                part=part,
                payloads=payloads,
                text_type="input_text",
                omitted_reason="invalid_image_reference_for_openai_responses",
                attachment_type="image",
                mime_type=mime_type,
                reference=reference,
            )
        )

    def _normalize_direct_responses_input_item(
        self,
        item: _ResponseItem,
        *,
        context: str,
    ) -> _ResponseItem:
        item_type = item.get("type")
        if item_type == "mcp_approval_response":
            approval_request_id = item.get("approval_request_id")
            approve = item.get("approve")
            if (
                not isinstance(approval_request_id, str)
                or not approval_request_id.strip()
                or not isinstance(approve, bool)
            ):
                raise ValueError(
                    f"OpenAI mcp_approval_response {context} requires approval_request_id:str and approve:bool"
                )
            normalized: _ResponseItem = {
                "type": "mcp_approval_response",
                "approval_request_id": approval_request_id.strip(),
                "approve": approve,
            }
            reason = item.get("reason")
            if isinstance(reason, str) and reason.strip():
                normalized["reason"] = reason.strip()
            return normalized
        if item_type == "web_search_call":
            return self._normalize_web_search_call_input(item)
        if item_type == "shell_call_output":
            return self._normalize_shell_call_output_input(item)
        if item_type == "computer_call_output":
            return self._normalize_computer_call_output_input(item)
        if item_type == "tool_search_output":
            return self._normalize_tool_search_output_input(item)
        if item_type == "apply_patch_call_output":
            return self._normalize_apply_patch_call_output_input(item)
        if item_type == "code_interpreter_call":
            return self._normalize_code_interpreter_call_input(item)
        if item_type == "program":
            return self._normalize_program_call_input(item)
        if item_type == "compaction":
            return self._normalize_compaction_input(item)
        if item_type == "image_generation_call":
            return self._normalize_image_generation_call_input(item)
        if item_type in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
            return self._normalize_multi_agent_item_input(item)
        if item_type in PERSISTENT_DIRECT_INPUT_TYPES:
            normalized_timing_item = normalize_direct_input_item(item)
            if normalized_timing_item is not None:
                return normalized_timing_item
        raise ValueError(f"Unsupported direct Responses input item type: {item_type!r}")

    @staticmethod
    def _record_image_generation_item_id(
        item: _ResponseItem,
        native_image_generation_call_ids: set[str],
    ) -> None:
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id.strip():
            native_image_generation_call_ids.add(item_id.strip())
