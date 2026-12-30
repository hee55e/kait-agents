"""
Anthropic Message Formatter

Anthropic Claude API를 위한 메시지 변환
"""

import json
import logging
import uuid
from typing import Any

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.tool_result_normalizer import materialize_tool_result_content, project_tool_result_for_model_message
from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.core.common.handlers.multimodal_parts.execution.image import (
    ImageNormalizationError,
    prepare_base64_image_for_provider,
)
from kait_os_main.core.llm_direct.formatters.base import BaseMessageFormatter
from kait_os_main.core.llm_direct.message import Message

logger = logging.getLogger(__name__)


class AnthropicMessageFormatter(BaseMessageFormatter):
    """
    Anthropic Claude 메시지 포맷터

    특이 사항:
    - tool_result는 user 메시지의 content 배열로 배치 처리
    - image는 source.type="base64" | "url" 형식
    - tool_use는 assistant content에 직접 포함
    """

    _SUPPORTED_IMAGE_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})

    @classmethod
    def _prepare_base64_image_block(cls, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            payload, media_type = prepare_base64_image_for_provider(
                value,
                supported_mime_types=cls._SUPPORTED_IMAGE_MEDIA_TYPES,
            )
        except ImageNormalizationError as exc:
            logger.warning("[AnthropicFormatter] Dropping invalid provider-bound image: %s", exc)
            return None
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": payload},
        }

    @staticmethod
    def _has_meaningful_assistant_content(content: Any) -> bool:
        if content is None:
            return False
        if isinstance(content, str):
            return bool(content.strip())
        if not isinstance(content, list):
            return True
        if not content:
            return False

        for block in content:
            if isinstance(block, dict):
                block_type = block.get("type")
                if block_type == "text":
                    if str(block.get("text") or "").strip():
                        return True
                    continue
                return True
            if str(block).strip():
                return True
        return False

    @staticmethod
    def _normalize_tool_caller(caller: Any) -> dict[str, Any] | None:
        if caller is None:
            return None
        if hasattr(caller, "model_dump"):
            candidate = caller.model_dump(exclude_none=True)
        elif hasattr(caller, "__dict__"):
            candidate = dict(vars(caller))
        elif isinstance(caller, dict):
            candidate = dict(caller)
        else:
            return None
        return candidate if isinstance(candidate, dict) and candidate else None

    @staticmethod
    def _is_tool_result_block(block: Any) -> bool:
        return isinstance(block, dict) and str(block.get("type") or "").strip().lower() == "tool_result"

    @classmethod
    def _content_starts_with_tool_result(cls, content: Any) -> bool:
        return isinstance(content, list) and bool(content) and cls._is_tool_result_block(content[0])

    @staticmethod
    def _content_has_block_type(content: Any, block_type: str) -> bool:
        if not isinstance(content, list):
            return False
        expected = str(block_type or "").strip().lower()
        return any(
            isinstance(block, dict) and str(block.get("type") or "").strip().lower() == expected
            for block in content
        )

    @classmethod
    def _latest_assistant_has_server_tool_use(cls, messages: list[dict[str, Any]]) -> bool:
        for message in reversed(messages):
            if message.get("role") != "assistant":
                continue
            return cls._content_has_block_type(message.get("content"), "server_tool_use")
        return False

    @classmethod
    def _merge_consecutive_user_messages_after_tool_result(
        cls,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Keep Anthropic client-tool continuations in one user content array.

        Anthropic requires a tool_result response to immediately follow the
        assistant tool_use turn and requires tool_result blocks to come first in
        that user message. KAIT recursion may append an internal continuation
        user prompt right after the tool-result row. Fold consecutive user
        messages into the tool_result user message with all tool_result blocks
        first and any text after them.
        """
        merged: list[dict[str, Any]] = []
        for message in messages:
            if not (
                merged
                and message.get("role") == "user"
                and merged[-1].get("role") == "user"
                and cls._content_starts_with_tool_result(merged[-1].get("content"))
            ):
                merged.append(message)
                continue

            previous = dict(merged[-1])
            previous_content = previous.get("content")
            next_content = message.get("content")
            if not isinstance(previous_content, list):
                merged.append(message)
                continue
            if isinstance(next_content, list):
                next_parts = list(next_content)
            elif next_content is None:
                next_parts = []
            else:
                next_parts = [{"type": "text", "text": str(next_content)}]

            tool_result_parts: list[Any] = []
            trailing_parts: list[Any] = []
            for part in [*previous_content, *next_parts]:
                if cls._is_tool_result_block(part):
                    tool_result_parts.append(part)
                else:
                    trailing_parts.append(part)

            if cls._latest_assistant_has_server_tool_use(merged[:-1]):
                previous["content"] = tool_result_parts
                if trailing_parts:
                    logger.debug(
                        "[AnthropicFormatter] Dropped %d continuation part(s) after tool_result while server_tool_use is unresolved",
                        len(trailing_parts),
                    )
            else:
                previous["content"] = [*tool_result_parts, *trailing_parts]
            merged[-1] = previous
        return merged

    @classmethod
    def _normalize_tool_use_block(cls, part: dict[str, Any]) -> dict[str, Any]:
        tool_use_id = part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
        tool_name = part.get("name") or part.get("tool_name")
        tool_input = part.get("input") if isinstance(part.get("input"), dict) else part.get("args")
        normalized: dict[str, Any] = {"type": "tool_use"}
        if tool_use_id:
            normalized["id"] = tool_use_id
        if tool_name:
            normalized["name"] = tool_name
        normalized["input"] = tool_input if isinstance(tool_input, dict) else {}
        caller = cls._normalize_tool_caller(part.get("caller"))
        if caller:
            normalized["caller"] = caller
        return normalized

    def _normalize_tool_result_block(self, part: dict[str, Any]) -> dict[str, Any]:
        tool_use_id = part.get("tool_use_id") or part.get("tool_call_id") or part.get("id")
        normalized: dict[str, Any] = {"type": "tool_result"}
        if tool_use_id:
            normalized["tool_use_id"] = tool_use_id
        if "content" in part:
            normalized["content"] = self._normalize_tool_result_content(part.get("content"))
        if part.get("is_error") is True:
            normalized["is_error"] = True
        return normalized

    def format_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        """
        Base format_messages를 호출하고, content가 비어있는지 검사하여 수정
        Anthropic 4.6에서는 빈 assistant turn을 가짜 placeholder로 채우지 않는다.
        """
        formatted_messages = super().format_messages(messages)
        sanitized_messages: list[dict[str, Any]] = []

        for msg in formatted_messages:
            if msg.get("role") == "assistant":
                content = msg.get("content")
                if isinstance(content, list):
                    sanitized_content: list[Any] = []
                    dropped_images = 0
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "image":
                            dropped_images += 1
                            continue
                        sanitized_content.append(block)
                    if dropped_images:
                        msg["content"] = sanitized_content
                        content = sanitized_content
                        logger.debug(
                            "[AnthropicFormatter] Dropped %d image block(s) from assistant turn (contract: assistant image disallowed)",
                            dropped_images,
                        )
                if not self._has_meaningful_assistant_content(content):
                    logger.info(
                        "[AnthropicFormatter] Dropping empty assistant turn instead of injecting synthetic prefill"
                    )
                    continue

            sanitized_messages.append(msg)

        return self._merge_consecutive_user_messages_after_tool_result(sanitized_messages)

    def format_tool_message(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """
        Anthropic 형식의 tool_result 블록 생성

        Anthropic은 tool_result를 user 메시지의 content에 포함
        """
        return {
            "type": "tool_result",
            "tool_use_id": tool_call_id,
            "content": self._normalize_tool_result_content(content),
        }

    def format_tool_calls(
        self,
        tool_calls: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        Anthropic 형식의 tool_use 블록 배열 생성

        Anthropic: assistant content에 tool_use 블록 직접 포함
        """
        formatted = []
        for tc in tool_calls:
            # 이미 Anthropic 형식인 경우
            if tc.get("type") == "tool_use":
                formatted.append(tc)
                continue

            tool_name = tc.get("name", "")
            if not tool_name:
                logger.warning(f"Skipping tool_call with empty name: {tc}")
                continue

            tool_use_id = tc.get("tool_use_id") or tc.get("id")
            args = tc.get("args") or tc.get("input", {})

            formatted.append(
                {
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": tool_name,
                    "input": args if isinstance(args, dict) else {},
                }
            )
            caller = self._normalize_tool_caller(tc.get("caller"))
            if caller:
                formatted[-1]["caller"] = caller

        return formatted

    def format_content(
        self,
        content: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        Anthropic 형식의 멀티모달 콘텐츠 변환

        Anthropic: type="text" | type="image" (source 포함)
        """
        converted = []
        for part in content:
            if not isinstance(part, dict):
                converted.append(part)
                continue

            part_type = part.get("type")

            if part_type == "text":
                converted.append(part)

            elif part_type == "thinking":
                thinking_value = part.get("thinking") or part.get("text") or part.get("content") or ""
                normalized_thinking = {"type": "thinking", "thinking": thinking_value}
                signature = part.get("signature")
                if signature:
                    normalized_thinking["signature"] = signature
                converted.append(normalized_thinking)

            elif part_type == "inline_data":
                # Gemini inline_data → Anthropic image. Validate bytes at the final provider boundary.
                image_block = self._prepare_base64_image_block(part.get("data"))
                if image_block is not None:
                    converted.append(image_block)
                else:
                    logger.warning("[AnthropicFormatter] inline_data did not contain a valid image")

            elif part_type == "image":
                # 이미 Anthropic 형식
                converted.append(part)

            elif part_type == "file":
                mime_type = str(part.get("mime_type") or part.get("mime") or "").strip().lower()
                filename = str(part.get("filename") or part.get("file_name") or "file").strip()
                file_data = part.get("file_data") or part.get("content_base64") or part.get("data")
                if mime_type == "application/pdf" and isinstance(file_data, str) and file_data:
                    _, base64_data = parse_base64_data_url(file_data)
                    if not base64_data:
                        base64_data = file_data
                    converted.append(
                        {
                            "type": "document",
                            "source": {
                                "type": "base64",
                                "media_type": "application/pdf",
                                "data": base64_data,
                            },
                            "title": filename,
                        }
                    )
                else:
                    reference = part.get("file_url") or part.get("reference") or part.get("url")
                    if mime_type == "application/pdf" and isinstance(reference, str) and reference.startswith("http"):
                        converted.append(
                            {
                                "type": "document",
                                "source": {"type": "url", "url": reference},
                                "title": filename,
                            }
                        )
                    else:
                        converted.append({"type": "text", "text": f"[Unsupported file for Anthropic: {filename}]"})

            elif part_type == "image_url":
                # OpenAI image_url → Anthropic image
                image_url_data = part.get("image_url", {})
                url = image_url_data.get("url", "")

                if url.startswith("data:"):
                    image_block = self._prepare_base64_image_block(url)
                    if image_block is not None:
                        converted.append(image_block)
                else:
                    # HTTP URL
                    converted.append({"type": "image", "source": {"type": "url", "url": url}})

            elif part_type == "tool_use":
                converted.append(self._normalize_tool_use_block(part))

            elif part_type == "tool_result":
                converted.append(self._normalize_tool_result_block(part))

            else:
                converted.append(part)

        return converted

    def _normalize_tool_result_content(self, content: Any) -> Any:
        normalized_content = project_tool_result_for_model_message(content)
        if isinstance(normalized_content, list):
            return self.format_content(normalized_content)
        return normalized_content

    def format_tool_result_for_history(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
        is_error: bool = False,
    ) -> dict[str, Any]:
        """
        Anthropic: tool_result 블록 (나중에 배치 처리됨)
        """
        result = {
            "type": "tool_result",
            "tool_use_id": tool_call_id,
            "content": self._normalize_tool_result_content(content),
        }
        if is_error:
            result["is_error"] = True
        return result

    def requires_batched_tool_results(self) -> bool:
        """Anthropic은 배치 처리 필요"""
        return True

    def create_batched_tool_results_message(
        self,
        tool_results: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        모든 tool_result를 단일 user 메시지로 묶음
        """
        return {
            "role": "user",
            "content": tool_results,
        }

    def format_tool_result_as_message(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """Anthropic: role="user" + tool_result 블록"""
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_call_id,
                    "content": self._normalize_tool_result_content(content),
                }
            ],
        }

    def should_append_tool_calls_to_content(self) -> bool:
        """Anthropic은 tool_use를 content에 포함"""
        return True

    def format_tool_calls_for_content(
        self,
        tool_calls: list[dict[str, Any]],
        existing_content: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """tool_use 블록을 content에 추가"""
        result = list(existing_content)  # 복사
        existing_ids: set[str] = set()
        existing_signatures: set[str] = set()

        for block in result:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue

            existing_id = block.get("id") or block.get("tool_use_id")
            if existing_id:
                existing_ids.add(str(existing_id))

            name = block.get("name") or ""
            input_payload = block.get("input") if isinstance(block.get("input"), dict) else {}
            try:
                signature = f"{name}::{json.dumps(input_payload, sort_keys=True, ensure_ascii=False)}"
            except Exception:
                signature = f"{name}::{input_payload}"
            existing_signatures.add(signature)

        for tc in tool_calls:
            tool_name = tc.get("name", "")
            if not tool_name:
                logger.warning(f"Skipping tool_call with empty name: {tc}")
                continue

            tool_use_id = tc.get("tool_use_id") or tc.get("id")
            args = tc.get("args") or tc.get("input", {})
            safe_args = args if isinstance(args, dict) else {}

            if tool_use_id and str(tool_use_id) in existing_ids:
                logger.debug("[AnthropicFormatter] Skip duplicate tool_use id=%s", tool_use_id)
                continue
            try:
                signature = f"{tool_name}::{json.dumps(safe_args, sort_keys=True, ensure_ascii=False)}"
            except Exception:
                signature = f"{tool_name}::{safe_args}"
            if signature in existing_signatures:
                logger.debug("[AnthropicFormatter] Skip duplicate tool_use signature for %s", tool_name)
                continue

            result.append(
                {
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": tool_name,
                    "input": safe_args,
                }
            )
            caller = self._normalize_tool_caller(tc.get("caller"))
            if caller:
                result[-1]["caller"] = caller

            if tool_use_id:
                existing_ids.add(str(tool_use_id))
            existing_signatures.add(signature)

        return result

    def ensure_unique_tool_call_ids(
        self,
        messages: list[Any],
        tool_calls: list[dict[str, Any]],
        ai_message: Any | None = None,
    ) -> None:
        """Anthropic: tool_use_id 중복 검사 및 수정"""
        if not tool_calls or not ai_message:
            return

        # 1. 기존 ID 수집
        existing_ids = set()
        for msg in messages:
            # Message 객체 또는 Dict 처리
            role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else None)
            content = getattr(msg, "content", None) or (msg.get("content") if isinstance(msg, dict) else None)

            if role == "assistant" and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == ContentPartType.TOOL_USE.value:
                        tid = block.get("tool_use_id") or block.get("id")
                        if tid:
                            existing_ids.add(tid)

        # 2. 새 메시지의 ID 검사
        # ai_message.content는 리스트여야 함
        ai_content = getattr(ai_message, "content", [])
        if not isinstance(ai_content, list):
            return

        tool_use_blocks = [
            b for b in ai_content if isinstance(b, dict) and b.get("type") == ContentPartType.TOOL_USE.value
        ]

        if len(tool_use_blocks) != len(tool_calls):
            logger.warning(
                f"[AnthropicFormatter] Tool use block count mismatch ({len(tool_use_blocks)} vs {len(tool_calls)}). Skipping sanitization."
            )
            return

        for i, block in enumerate(tool_use_blocks):
            orig_id = block.get("tool_use_id") or block.get("id")

            if not orig_id or orig_id in existing_ids:
                new_id = str(uuid.uuid4())
                logger.warning(f"[AnthropicFormatter] Sanitizing tool_use_id: '{orig_id}' -> '{new_id}'")

                block["tool_use_id"] = new_id
                # tool_calls 리스트도 동기화
                if i < len(tool_calls):
                    tool_calls[i]["id"] = new_id

                existing_ids.add(new_id)
            else:
                existing_ids.add(orig_id)
