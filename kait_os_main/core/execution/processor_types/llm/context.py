"""
Context Management for LLMProcessorType.

Handles extraction and conversion of context data (history, messages).
"""

import logging
from typing import Any

from kait_os_main.core.common.session_compaction_context import (
    convert_history_payload_to_messages,
    extract_history_messages_from_context,
)
from kait_os_main.core.context.message_timestamps import (
    CURRENT_INPUT_RECEIVED_AT,
    HISTORY_REPLAY_REQUIRED,
    MESSAGE_TIMESTAMP_POLICY,
    MESSAGE_TIMING,
    TIMESTAMPED_MODEL_HISTORY,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


class ContextManager:
    """Manages context processing for LLM interactions."""

    extract_history_messages_from_context = staticmethod(extract_history_messages_from_context)
    convert_history_payload_to_messages = staticmethod(convert_history_payload_to_messages)

    @staticmethod
    def _normalize_structured_context(context_payload: Any) -> Any:
        structured_context = context_payload
        if isinstance(structured_context, dict):
            structured_context = structured_context.get("context")
        return structured_context

    @staticmethod
    def _resolve_system_prompt_text(structured_context: Any, llm_config: Any) -> str:
        if structured_context and hasattr(structured_context, "system_prompt") and structured_context.system_prompt:
            system_prompt_text = structured_context.system_prompt
            logger.info(
                "[ContextManager] Using system_prompt from SystemPromptFilter (%s chars)",
                len(system_prompt_text),
            )
            return system_prompt_text

        if (
            structured_context
            and hasattr(structured_context, "final_text_prompt")
            and structured_context.final_text_prompt
        ):
            system_prompt_text = structured_context.final_text_prompt
            logger.info(
                "[ContextManager] Using final_text_prompt as system prompt (%s chars)",
                len(system_prompt_text),
            )
            return system_prompt_text

        logger.info("[ContextManager] Using config.system_prompt fallback (Graph-Only mode)")
        return llm_config.system_prompt or ""

    def _append_history_messages(self, messages: list[Message], structured_context: Any) -> bool:
        history_payload = (
            structured_context.history_messages
            if (structured_context and hasattr(structured_context, "history_messages"))
            else []
        )
        if not history_payload:
            logger.info("[ContextManager] No history messages found in context.")
            return False

        history_messages, has_multimodal_in_db = self.convert_history_payload_to_messages(history_payload)
        messages.extend(history_messages)
        logger.info("[ContextManager] Using %s history messages from context.", len(history_messages))
        return has_multimodal_in_db

    @staticmethod
    def _clone_request_metadata(request_metadata: Any) -> dict[str, Any] | None:
        if not isinstance(request_metadata, dict) or not request_metadata:
            return None
        cloned = clone_json_value(request_metadata)
        return cloned if isinstance(cloned, dict) else dict(request_metadata)

    @staticmethod
    def _append_structured_user_prompt(
        messages: list[Message],
        structured_context: Any,
        request_metadata: Any = None,
    ) -> bool:
        user_prompt_payload = getattr(structured_context, "user_prompt", None) if structured_context else None
        pre_input_context_payload = (
            getattr(structured_context, "pre_input_context", None) if structured_context else None
        )
        # Pre-input context rides at the head of the user message: it must reach the
        # model after history and before the current question, and the user message
        # is this lane's only carrier. It is never persisted with the user text, so
        # it stays a per-turn projection rather than becoming history.
        #
        # It requires that carrier. Without a user_prompt part this lane would have
        # to invent a user message to deliver itself, which would change what the
        # model reads as the current question; leave delivery to the caller instead.
        if pre_input_context_payload and user_prompt_payload:
            user_prompt_payload = [*pre_input_context_payload, *user_prompt_payload]
        if not user_prompt_payload:
            return False

        metadata = ContextManager._clone_request_metadata(request_metadata)
        history_metadata = ContextManager._extract_history_metadata(structured_context)
        timestamp = history_metadata.get(CURRENT_INPUT_RECEIVED_AT)
        if history_metadata.get(TIMESTAMPED_MODEL_HISTORY) is True and timestamp:
            metadata = {**(metadata or {}), MESSAGE_TIMING: timestamp}
        from kait_os_main.core.context.user_prompt_boundary import carry_boundary

        user_message = carry_boundary(structured_context, Message.user(user_prompt_payload, metadata=metadata))
        delivery = getattr(structured_context, "_pin_delivery", None)
        if delivery is not None:
            user_message._pin_input = delivery
        messages.append(user_message)
        logger.info(
            "[ContextManager] Appended structured user prompt with %s parts.",
            len(user_prompt_payload),
        )
        return True

    @staticmethod
    def _build_graph_only_user_message(
        input_text: str,
        multimodal_content: Any,
        request_metadata: Any = None,
    ) -> Message:
        user_metadata = ContextManager._clone_request_metadata(request_metadata)
        if not multimodal_content:
            logger.debug(
                "[ContextManager] Graph-Only node: using input_text as user message (%s chars): %r...",
                len(input_text),
                input_text[:200],
            )
            return Message.user(input_text, metadata=user_metadata)

        user_content: list[dict[str, Any]] = []
        if input_text:
            user_content.append({"type": "text", "text": input_text})
        if isinstance(multimodal_content, list):
            user_content.extend(multimodal_content)
        elif isinstance(multimodal_content, dict):
            user_content.append(multimodal_content)

        logger.debug(
            "[ContextManager] Graph-Only node: using multimodal content (text: %s chars, parts: %s)",
            len(input_text) if input_text else 0,
            len(user_content),
        )
        return Message.user(user_content, metadata=user_metadata)

    @staticmethod
    def _extract_history_metadata(structured_context: Any) -> dict[str, Any]:
        if not structured_context or not hasattr(structured_context, "history_metadata"):
            return {}
        history_metadata = getattr(structured_context, "history_metadata", None)
        return history_metadata if isinstance(history_metadata, dict) else {}

    @staticmethod
    def _attach_transient_history_metadata(
        messages: list[Message], structured_context: Any
    ) -> None:
        """Expose history-level provider state without mutating processor config.

        ChatHistoryFilter can derive provider-native continuation handles such as
        OpenAI ``previous_response_id`` from persisted history. They must remain
        transient request metadata: provider runtime may consume them, while they
        are not rendered into prompt text and do not become ProcessorUnit config.
        """
        if not messages:
            return
        history_metadata = ContextManager._extract_history_metadata(structured_context)
        previous_response_id = history_metadata.get("openai_previous_response_id")
        requires_replay = history_metadata.get(HISTORY_REPLAY_REQUIRED) is True
        if not requires_replay and (not isinstance(previous_response_id, str) or not previous_response_id.strip()):
            return

        existing_metadata = messages[0].metadata if isinstance(messages[0].metadata, dict) else {}
        messages[0].metadata = dict(existing_metadata)
        if requires_replay:
            messages[0].metadata[HISTORY_REPLAY_REQUIRED] = True
            if history_metadata.get(TIMESTAMPED_MODEL_HISTORY) is True:
                messages[0].metadata[TIMESTAMPED_MODEL_HISTORY] = True
        elif isinstance(previous_response_id, str):
            messages[0].metadata["openai_previous_response_id"] = previous_response_id.strip()

    @staticmethod
    def _handle_missing_user_prompt(
        messages: list[Message],
        structured_context: Any,
        input_text: str,
        multimodal_content: Any,
        request_metadata: Any = None,
    ) -> None:
        is_graph_only_node = structured_context is None
        if is_graph_only_node and (input_text or multimodal_content):
            messages.append(
                ContextManager._build_graph_only_user_message(
                    input_text,
                    multimodal_content,
                    request_metadata=request_metadata,
                )
            )
            return

        if is_graph_only_node:
            logger.warning(
                "[ContextManager] Graph-Only node has no input_text and no multimodal_content. LLM will not receive user input."
            )
            return

        logger.info(
            "[ContextManager] ProcessorUnit: no user_prompt filters configured. LLM will not receive user input (user intent)."
        )

    def assemble_messages(
        self,
        context_payload: Any,
        llm_config: Any,
        input_text: str,
        multimodal_content: Any,
        llm_instance_config: dict[str, Any] | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> tuple[list[Message], bool]:
        """Assemble final messages from system prompt, history, and user input."""
        _ = llm_instance_config
        structured_context = self._normalize_structured_context(context_payload)
        messages: list[Message] = []

        system_prompt_text = self._resolve_system_prompt_text(structured_context, llm_config)
        if self._extract_history_metadata(structured_context).get(TIMESTAMPED_MODEL_HISTORY) is True:
            system_prompt_text = "\n\n".join(filter(None, (system_prompt_text, MESSAGE_TIMESTAMP_POLICY)))
        messages.append(Message.system(system_prompt_text))

        has_multimodal_in_db = self._append_history_messages(messages, structured_context)

        if not self._append_structured_user_prompt(
            messages,
            structured_context,
            request_metadata=request_metadata,
        ):
            self._handle_missing_user_prompt(
                messages,
                structured_context,
                input_text,
                multimodal_content,
                request_metadata=request_metadata,
            )

        self._attach_transient_history_metadata(messages, structured_context)

        return messages, has_multimodal_in_db
