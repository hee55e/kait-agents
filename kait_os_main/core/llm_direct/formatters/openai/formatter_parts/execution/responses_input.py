"""Chat-message → Responses API ``input`` itemization."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; structural extraction preserves the existing OpenAI formatter wire types

import logging
from typing import Any, TypeAlias

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.provider_special_tokens import sanitize_wire_messages

from .responses_content import (
    OpenAIResponsesContentTranslationMixin,
    _ResponsesMessageBuffer,
)

logger = logging.getLogger(__name__)

_ResponseItem: TypeAlias = dict[str, Any]


def _wire_caller(value: Any) -> Any:
    # JSON storage may reorder object fields between the live call and replay.
    if isinstance(value, dict):
        return {key: _wire_caller(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_wire_caller(item) for item in value]
    return value

class OpenAIResponsesInputMixin(OpenAIResponsesContentTranslationMixin):
    """Translate chat-completion shaped messages into Responses ``input`` items.

    Assistant tool calls become stand-alone ``function_call`` items, tool
    results become ``function_call_output`` items, and provider-native replay
    items are emitted verbatim between message items.
    """

    def format_messages_for_responses_api(
        self,
        messages: list[dict[str, Any]],
        *,
        normalize_input_images_to_jpeg: bool = False,
    ) -> list[dict[str, Any]]:
        """Translate chat-completion messages to Responses API input items."""
        converted: list[_ResponseItem] = []
        native_image_generation_call_ids: set[str] = set()
        legacy_image_generation_tool_call_ids: set[str] = set()
        pending_image_generation_input_images: list[_ResponseItem] = []
        # GPT-5.6 Programmatic Tool Calling: program-issued function call의
        # caller 링크. function_call_output은 짝이 되는 function_call의 caller를
        # 변경 없이 되돌려줘야 프로그램이 재개된다.
        program_caller_by_call_id: dict[str, Any] = {}
        generated_image_history_carryover_policy = self._resolve_generated_image_history_carryover_policy()

        for message in messages or []:
            if self._append_top_level_responses_input_item(
                message,
                converted=converted,
                native_image_generation_call_ids=(native_image_generation_call_ids),
            ):
                continue

            role = message.get("role", "user")
            raw_content = message.get("content")
            assistant_tool_calls = self._resolve_responses_assistant_tool_calls(
                role=role,
                raw_content=raw_content,
                tool_calls=message.get("tool_calls"),
            )

            if role == "tool":
                self._append_responses_tool_result_message(
                    message,
                    raw_content=raw_content,
                    converted=converted,
                    image_generation_call_ids=(
                        native_image_generation_call_ids | legacy_image_generation_tool_call_ids
                    ),
                    program_caller_by_call_id=program_caller_by_call_id,
                )
                continue

            content_list = self._normalize_responses_message_content(
                raw_content,
                role=role,
            )
            if self._queue_generated_image_only_assistant_message(
                content_list,
                role=role,
                policy=generated_image_history_carryover_policy,
                pending_images=pending_image_generation_input_images,
                normalize_input_images_to_jpeg=normalize_input_images_to_jpeg,
            ):
                continue

            buffer = _ResponsesMessageBuffer(converted, role)
            self._translate_responses_content_parts(
                content_list,
                buffer=buffer,
                generated_image_history_carryover_policy=(generated_image_history_carryover_policy),
                pending_image_generation_input_images=(pending_image_generation_input_images),
                native_image_generation_call_ids=(native_image_generation_call_ids),
                normalize_input_images_to_jpeg=normalize_input_images_to_jpeg,
            )
            self._finalize_responses_message_items(
                buffer=buffer,
                assistant_tool_calls=assistant_tool_calls,
                legacy_image_generation_tool_call_ids=(legacy_image_generation_tool_call_ids),
                program_caller_by_call_id=program_caller_by_call_id,
                pending_image_generation_input_images=(pending_image_generation_input_images),
                generated_image_history_carryover_policy=(generated_image_history_carryover_policy),
            )

        # Same wire-boundary rule as the chat path: a reserved chat-template
        # token inside item text is a provider protocol violation, and persisted
        # history replays it on every turn. Structured image items are untouched.
        return sanitize_wire_messages(converted)

    def _append_top_level_responses_input_item(
        self,
        message: _ResponseItem,
        *,
        converted: list[_ResponseItem],
        native_image_generation_call_ids: set[str],
    ) -> bool:
        message_type = message.get("type")
        self._raise_for_unsupported_legacy_local_shell(message_type)
        if message_type not in {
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
        }:
            return False

        normalized = self._normalize_direct_responses_input_item(
            message,
            context="input",
        )
        if message_type == "image_generation_call":
            self._record_image_generation_item_id(
                normalized,
                native_image_generation_call_ids,
            )
        converted.append(normalized)
        return True

    def _resolve_responses_assistant_tool_calls(
        self,
        *,
        role: Any,
        raw_content: Any,
        tool_calls: Any,
    ) -> list[_ResponseItem] | None:
        if role != "assistant":
            return None
        if not isinstance(tool_calls, list) or not tool_calls:
            tool_calls = self._extract_assistant_tool_calls_from_content(raw_content)
        if isinstance(tool_calls, list) and tool_calls:
            return self.format_tool_calls(tool_calls)
        return None

    def _append_responses_tool_result_message(
        self,
        message: _ResponseItem,
        *,
        raw_content: Any,
        converted: list[_ResponseItem],
        image_generation_call_ids: set[str],
        program_caller_by_call_id: dict[str, Any],
    ) -> None:
        if self._is_image_generation_tool_result_message(
            message,
            image_generation_call_ids,
        ):
            return

        tool_call_id = message.get("tool_call_id", "")
        message_metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else None
        function_call_output_item: _ResponseItem = {
            "type": "function_call_output",
            "call_id": tool_call_id,
            "output": self._build_responses_tool_output_payload(
                raw_content,
                message_metadata=message_metadata,
            ),
        }
        caller = message.get("caller")
        if not caller and message_metadata:
            caller = message_metadata.get("caller")
        if not caller and tool_call_id:
            caller = program_caller_by_call_id.get(tool_call_id)
        if caller:
            function_call_output_item["caller"] = _wire_caller(caller)
        converted.append(function_call_output_item)

    @staticmethod
    def _normalize_responses_message_content(
        raw_content: Any,
        *,
        role: Any,
    ) -> list[Any]:
        if isinstance(raw_content, list):
            return raw_content
        if raw_content is None:
            return []
        if isinstance(raw_content, str):
            return [
                {
                    "type": ContentPartType.TEXT.value,
                    "text": raw_content,
                }
            ]
        raise ValueError(
            f"OpenAI Responses input content must be list|string|null (role={role}); "
            "automatic serialization is disabled."
        )

    def _queue_generated_image_only_assistant_message(
        self,
        content_list: list[Any],
        *,
        role: Any,
        policy: str,
        pending_images: list[_ResponseItem],
        normalize_input_images_to_jpeg: bool,
    ) -> bool:
        if role != "assistant" or not self._is_assistant_generated_image_only_content(content_list):
            return False

        if policy != "never":
            image_entries = self._build_image_generation_history_input_images(
                content_list,
                normalize_to_jpeg=normalize_input_images_to_jpeg,
            )
            if image_entries:
                pending_images[:] = image_entries
                logger.debug(
                    "[OpenAIFormatter] Queued %d generated image input(s) for stateless image edit continuity.",
                    len(image_entries),
                )
            elif self._is_unresolved_generated_image_reference_content(content_list):
                logger.debug(
                    "[OpenAIFormatter] Keeping native image_generation_call replay and skipping local generated-image placeholder."
                )
            else:
                logger.debug(
                    "[OpenAIFormatter] Skipping assistant generated-image placeholder because native image_generation_call history is already replayed."
                )
        else:
            logger.debug(
                "[OpenAIFormatter] Skipping assistant generated-image placeholder because Responses input cannot carry assistant images."
            )
        return True

    def _finalize_responses_message_items(
        self,
        *,
        buffer: _ResponsesMessageBuffer,
        assistant_tool_calls: list[_ResponseItem] | None,
        legacy_image_generation_tool_call_ids: set[str],
        program_caller_by_call_id: dict[str, Any],
        pending_image_generation_input_images: list[_ResponseItem],
        generated_image_history_carryover_policy: str,
    ) -> None:
        if buffer.role == "assistant" and assistant_tool_calls:
            if buffer.translated_parts:
                buffer.converted.append(buffer.build_message_item())
            self._append_responses_function_call_items(
                assistant_tool_calls,
                converted=buffer.converted,
                legacy_image_generation_tool_call_ids=(legacy_image_generation_tool_call_ids),
                program_caller_by_call_id=program_caller_by_call_id,
            )
            return

        if buffer.role == "user" and pending_image_generation_input_images:
            if self._should_attach_pending_generated_image_history(
                policy=generated_image_history_carryover_policy,
            ):
                buffer.translated_parts.extend(pending_image_generation_input_images)
            else:
                logger.debug(
                    "[OpenAIFormatter] Dropped %d pending generated image input(s); generated-image history is preserved for rendering/native Responses continuity but is not auto-attached as input_image.",
                    len(pending_image_generation_input_images),
                )
            pending_image_generation_input_images.clear()

        if buffer.translated_parts or not buffer.emitted_direct_input_item:
            buffer.converted.append(buffer.build_message_item())

    def _append_responses_function_call_items(
        self,
        tool_calls: list[_ResponseItem],
        *,
        converted: list[_ResponseItem],
        legacy_image_generation_tool_call_ids: set[str],
        program_caller_by_call_id: dict[str, Any],
    ) -> None:
        for tool_call in tool_calls:
            if self._is_image_generation_tool_call(tool_call):
                call_id = str(
                    tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("call_id") or ""
                ).strip()
                if call_id:
                    legacy_image_generation_tool_call_ids.add(call_id)
                continue

            function_payload = tool_call.get("function") or {}
            function_call_item: _ResponseItem = {
                "type": "function_call",
                "call_id": tool_call.get("id"),
                "name": function_payload.get("name"),
                "arguments": function_payload.get("arguments"),
            }
            caller = _wire_caller(tool_call.get("caller"))
            if caller:
                function_call_item["caller"] = caller
            call_id = tool_call.get("id")
            if isinstance(call_id, str) and call_id.strip():
                if caller:
                    program_caller_by_call_id[call_id.strip()] = caller
                else:
                    program_caller_by_call_id.pop(call_id.strip(), None)
            converted.append(function_call_item)
