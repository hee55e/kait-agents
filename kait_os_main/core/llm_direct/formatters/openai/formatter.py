"""
OpenAI Message Formatter

OpenAI API 및 호환 Provider(DeepSeek, Qwen, xAI 등)를 위한 메시지 변환
"""

import copy
import logging
from typing import Any, cast

from kait_os_main.core.common.content import is_media_part
from kait_os_main.core.common.image_media_type import detect_image_media_type_from_base64
from kait_os_main.core.common.provider_special_tokens import sanitize_wire_messages
from kait_os_main.core.common.tool_result_normalizer import (
    is_redacted_data_url_placeholder,
    materialize_tool_result_content_for_provider,
    restore_redacted_media_part_url,
    tool_result_content_has_media_part,
)
from kait_os_main.core.llm_direct.formatters.base import BaseMessageFormatter
from kait_os_main.utils.json_utils import safe_json_dumps

from .formatter_parts import (
    OpenAIChatToolCallMixin,
    OpenAIGeneratedImageHistoryMixin,
    OpenAIHistoricalAttachmentMixin,
    OpenAIMediaTypeMixin,
    OpenAIResponsesInputEntryMixin,
    OpenAIResponsesInputMixin,
    OpenAIResponsesReplayItemMixin,
    OpenAIResponsesToolOutputMixin,
)

from .formatter_parts.execution.chat_tool_calls import replay_arguments, restore_responses_batches
logger = logging.getLogger(__name__)


class OpenAIMessageFormatter(
    OpenAIChatToolCallMixin,
    OpenAIResponsesInputMixin,
    OpenAIResponsesToolOutputMixin,
    OpenAIResponsesReplayItemMixin,
    OpenAIGeneratedImageHistoryMixin,
    OpenAIResponsesInputEntryMixin,
    OpenAIHistoricalAttachmentMixin,
    OpenAIMediaTypeMixin,
    BaseMessageFormatter,
):
    """
    OpenAI 호환 메시지 포맷터

    지원 Provider:
    - openai (GPT-4, GPT-4o, etc.)
    - custom (OpenAI 호환 API)
    - deepseek
    - qwen
    - xai (Grok)
    - kimi

    Composition (see ``formatter_parts``):
    - Chat Completions surface: ``format_messages``, ``format_tool_message``,
      ``format_tool_calls``, ``format_content`` live here.
    - Responses API surface: ``format_messages_for_responses_api`` and its
      item/tool-output/replay/image-history helpers live in the mixins.
    """

    def __init__(
        self,
        provider_config: dict[str, Any] | None = None,
        base_url: str | None = None,
        *,
        preserve_input_image_dimensions: bool = False,
    ):
        self._provider_config = (
            provider_config if isinstance(provider_config, dict) else {}
        )
        self._base_url = base_url
        self._preserve_input_image_dimensions = preserve_input_image_dimensions
        self._preserve_tool_content_for_tool_role = False

    def _is_grok_provider(self) -> bool:
        base_url = self._resolve_base_url()
        if base_url:
            try:
                from urllib.parse import urlparse
                host = (urlparse(base_url).hostname or "").lower()
                if "x.ai" in host:
                    return True
            except ValueError:
                pass
        return False

    def _resolve_base_url(self) -> str | None:
        if isinstance(self._base_url, str) and self._base_url.strip():
            return self._base_url.strip()

        cfg = self._provider_config
        raw_nested = cfg.get("config")
        nested = raw_nested if isinstance(raw_nested, dict) else {}
        candidate = nested.get("base_url") or cfg.get("base_url")
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        return None

    @staticmethod
    def _tool_names_by_call_id(messages: list[Any]) -> dict[str, str]:
        """Resolve tool names from the assistant calls that issued them.

        A persisted tool row carries only ``tool_call_id``; the name lives on the
        assistant row's ``tool_calls`` (OpenAI ``function.name`` or KAIT-native
        ``name``) or in a ``tool_use`` content part. A turn-boundary re-render
        therefore cannot read it off the tool row, while a message appended live
        inside the turn carried ``Message.tool(..., name=...)``. Both paths meet
        at this formatter, so the name is filled here from the issuing call and
        the two wires stay byte-identical (measured 2026-12-25: a missing ``name``
        on 19 live-appended tool results split the wire at idx 172 and dropped
        22_550 cached input tokens).
        """
        names: dict[str, str] = {}
        for message in messages or []:
            if isinstance(message, dict):
                role = str(message.get("role") or "")
                tool_calls = message.get("tool_calls")
                content = message.get("content")
            else:
                role = str(getattr(message, "role", "") or "")
                tool_calls = getattr(message, "tool_calls", None)
                content = getattr(message, "content", None)
            if role != "assistant":
                continue
            for call in tool_calls or []:
                if not isinstance(call, dict):
                    continue
                call_id = str(
                    call.get("id") or call.get("tool_call_id") or call.get("tool_use_id") or ""
                ).strip()
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                name = str(function.get("name") or call.get("name") or "").strip()
                if call_id and name:
                    names[call_id] = name
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict) or str(part.get("type") or "") != "tool_use":
                        continue
                    call_id = str(part.get("id") or part.get("tool_use_id") or "").strip()
                    name = str(part.get("name") or "").strip()
                    if call_id and name:
                        names.setdefault(call_id, name)
        return names

    @staticmethod
    def _fill_tool_message_names(messages: list[Any], names: dict[str, str]) -> list[Any]:
        """Give a name-less tool message the name of the call that produced it.

        Never mutates the input rows: a missing name is filled on a shallow copy.
        An existing name is kept as-is (a standalone tool message with no
        assistant ``tool_calls`` keeps its own name).
        """
        if not names:
            return messages
        filled: list[Any] = []
        changed = False
        for message in messages:
            if isinstance(message, dict):
                call_id = str(message.get("tool_call_id") or "").strip()
                if message.get("role") == "tool" and not message.get("name") and call_id in names:
                    message = {**message, "name": names[call_id]}
                    changed = True
            else:
                call_id = str(getattr(message, "tool_call_id", "") or "").strip()
                if getattr(message, "role", None) == "tool" and not getattr(message, "name", None) and call_id in names:
                    message = copy.copy(message)
                    message.name = names[call_id]
                    changed = True
            filled.append(message)
        return filled if changed else messages

    def format_messages(
        self,
        messages: list[Any],
        *,
        preserve_tool_content: bool = False,
    ) -> list[dict[str, Any]]:
        prepared_messages = [
            self._synthesize_assistant_tool_calls(message)
            for message in (messages or [])
        ]
        # A multi-call batch is persisted as one row per call plus its tool rows,
        # while the live wire carried one assistant message holding every call.
        # Replaying the split rows diverges at that message and drops the whole
        # following prefix, so the attested batch is restored for every OpenAI
        # shaped wire, not only the Responses transport copy. The restore is
        # fail-closed on occurrence metadata and never mutates the input rows.
        prepared_messages = restore_responses_batches(prepared_messages)
        # A persisted tool row carries only tool_call_id; the tool name lives on
        # the assistant row's tool_calls. Filling it from the issuing call gives
        # the live wire and a turn-boundary re-render one shape (see
        # _tool_names_by_call_id). Runs after the batch restore so a restored
        # assistant message supplies every call id in its batch.
        prepared_messages = self._fill_tool_message_names(
            prepared_messages, self._tool_names_by_call_id(prepared_messages)
        )
        previous_mode = self._preserve_tool_content_for_tool_role
        self._preserve_tool_content_for_tool_role = bool(preserve_tool_content)
        try:
            formatted = super().format_messages(prepared_messages)
        finally:
            self._preserve_tool_content_for_tool_role = previous_mode

        if preserve_tool_content:
            # The base Chat representation drops is_error. Keep this negative
            # signal on the intermediate copy, never on the wire.
            for original, item in zip(prepared_messages, formatted, strict=True):
                if item.get("role") != "tool" or item.get("name") != "assets":
                    continue
                meta = getattr(original, "metadata", None) or {}
                if getattr(original, "is_error", False) or meta.get("error") or meta.get("error_code"):
                    item["is_error"] = True

        # One choke point for every OpenAI-shaped wire: reserved chat-template
        # tokens inside text are a provider-side protocol violation (measured
        # 400 on the custom endpoint), and persisted history replays them
        # forever. Structured image parts are unaffected.
        return cast(
            list[dict[str, Any]],
            sanitize_wire_messages(cast(list[dict[str, Any]], formatted)),
        )

    def format_tool_message(
        self,
        tool_call_id: str,
        content: Any,
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """
        OpenAI 형식의 tool 메시지 생성

        OpenAI는 role="tool", tool_call_id 필수
        """
        # Responses API 경로에서는 구조형 payload를 유지한다.
        if self._preserve_tool_content_for_tool_role:
            final_content = content
        else:
            # Chat Completions tool role accepts text and image content parts.
            # A media part serialized into a JSON string is invisible to the
            # model (measured 2026-12-07: an ``image_url`` buried in the tool
            # content string made the model answer "I have no pixel
            # information", while the same part as a structured tool content
            # part produced ``multimodal_tokens.image`` and the correct answer).
            # Keep media structured at this exact tool-result position and keep
            # everything else a JSON string, which stays the lowest common
            # denominator for strict compatibility endpoints.
            materialized_content = materialize_tool_result_content_for_provider(content)
            if materialized_content is None:
                final_content = ""
            elif isinstance(materialized_content, str):
                final_content = materialized_content
            elif tool_result_content_has_media_part(materialized_content):
                formatted_parts = self.format_content(materialized_content)
                # format_content demotes provider-illegal parts (file, video,
                # audio) to text. If no media survives that demotion, fall back
                # to the plain JSON string so strict endpoints never receive an
                # all-text parts array they may reject.
                if any(is_media_part(part) for part in formatted_parts):
                    final_content = formatted_parts
                elif formatted_parts:
                    final_content = safe_json_dumps(
                        formatted_parts, ensure_ascii=False
                    )
                else:
                    # Every part was dropped as provider-illegal (e.g. image
                    # bytes that do not decode as a supported raster). Dumping
                    # the emptied parts array would erase the tool result
                    # entirely and hand the model "[]"; keep the tool's own
                    # part payload as the JSON string so the non-string tool
                    # content contract still carries what the tool returned.
                    final_content = safe_json_dumps(
                        materialized_content, ensure_ascii=False
                    )
            else:
                final_content = safe_json_dumps(
                    materialized_content, ensure_ascii=False
                )

        message = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": final_content,
        }
        if tool_name:
            message["name"] = tool_name
        return message

    def format_tool_calls(
        self,
        tool_calls: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        OpenAI 형식의 tool_calls 배열 생성

        OpenAI: type="function", function={name, arguments}
        """
        formatted = []
        for tc in tool_calls:
            # 이미 OpenAI 형식인 경우에도 function.arguments는 provider 계약상 문자열이어야 한다.
            if tc.get("type") == "function" and "function" in tc:
                function_payload = tc.get("function")
                if not isinstance(function_payload, dict):
                    logger.warning(f"Skipping malformed OpenAI tool_call with non-dict function: {tc}")
                    continue
                preserved_function_payload = dict(function_payload)
                preserved_function_payload["arguments"] = self._coerce_tool_arguments_to_json_string(
                    preserved_function_payload.get("arguments")
                )
                if self._preserve_tool_content_for_tool_role and "replay_arguments" in tc:
                    preserved_function_payload["arguments"] = replay_arguments(tc, preserved_function_payload["arguments"])
                # Re-emit only OpenAI-legal tool_call keys. dict(tc) would forward
                # KAIT-internal fields (thought_signature = Gemini opaque replay blob,
                # extra_content = provider-nested extension, original_name = internal
                # rename record) onto the wire on cross-provider replay. Mirror the
                # clean shape the KAIT-native branch below already emits.
                preserved: dict[str, Any] = {
                    "type": "function",
                    "function": preserved_function_payload,
                }
                tc_id = tc.get("id")
                if tc_id:
                    preserved["id"] = tc_id
                caller = tc.get("caller")
                if caller:
                    preserved["caller"] = caller
                formatted.append(preserved)
                continue

            # KAIT 내부 형식에서 변환
            tool_name = tc.get("name", "")
            if not tool_name:
                logger.warning(f"Skipping tool_call with empty name: {tc}")
                continue

            args = tc.get("args", {})
            args_str = self._coerce_tool_arguments_to_json_string(args)

            formatted_tool_call: dict[str, Any] = {
                "id": tc.get("id", f"call_{len(formatted)}"),
                "type": "function",
                "function": {
                    "name": tool_name,
                    "arguments": args_str,
                },
            }
            caller = tc.get("caller")
            if caller:
                formatted_tool_call["caller"] = caller
            formatted.append(formatted_tool_call)

        return formatted

    def _chat_web_search_history(self, part: dict[str, Any]) -> dict[str, str]:
        # Responses replays extensible action objects. Chat renders visible text,
        # so only known public fields (also inside arrays) may cross this boundary.
        item = self._normalize_web_search_call_input(part)
        action = item["action"]
        public: dict[str, Any] = {
            key: action[key] for key in ("type", "query", "url", "pattern", "page_title")
            if isinstance(action.get(key), str)
        }
        if isinstance(action.get("queries"), list):
            public["queries"] = [q for q in action["queries"] if isinstance(q, str)]
        if isinstance(action.get("sources"), list):
            sources = []
            for source in action["sources"]:
                if not isinstance(source, dict) or not isinstance(source.get("url"), str):
                    continue
                entry: dict[str, Any] = {
                    key: source[key] for key in ("type", "url", "title", "source")
                    if isinstance(source.get(key), str)
                }
                if type(source.get("index")) is int:
                    entry["index"] = source["index"]
                sources.append(entry)
            public["sources"] = sources
        item["action"] = public
        text = safe_json_dumps(item, ensure_ascii=False, separators=(",", ":"))
        return {"type": "text", "text": "[Web search history] " + text}

    def project_chat_history(self, content: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Chat replay after call extraction; safe for counting without resolving media."""
        projected = []
        for part in content:
            kind = part.get("type") if isinstance(part, dict) else None
            if kind in (
                "thinking",
                "compaction",
                "tool_use",
                "tool_result",
                "multi_agent_call",
                "multi_agent_call_output",
                "agent_message",
            ):
                continue
            projected.append(self._chat_web_search_history(part) if kind == "web_search_call" else part)
        return projected

    def format_content(
        self,
        content: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        OpenAI 형식의 멀티모달 콘텐츠 변환

        OpenAI: type="text" | type="image_url"
        """
        if not self._preserve_tool_content_for_tool_role:
            content = self.project_chat_history(content)

        converted: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                converted.append(part)
                continue

            part_type = part.get("type")

            if part_type == "thinking":
                # Only the Responses intermediate reaches this branch. Never
                # reclassify private reasoning as visible assistant text.
                if self._build_responses_reasoning_input_item_from_thinking_part(part) is not None:
                    converted.append(dict(part))
                continue

            elif part_type == "text":
                converted.append(part)

            elif part_type == "image" and self._preserve_tool_content_for_tool_role:
                # Responses owns image source validation and per-part detail.
                converted.append(part)

            elif part_type == "image":
                # KAIT image → OpenAI image_url
                source = part.get("source", {})

                if source.get("type") == "base64":
                    base64_data = source.get("data", "")
                    declared_media_type = source.get("media_type")
                    provider_value = base64_data
                    if isinstance(base64_data, str) and not base64_data.strip().startswith("data:"):
                        provider_value = f"data:{declared_media_type or 'image/jpeg'};base64,{base64_data}"
                    prepared = self._prepare_provider_image_payload(provider_value)
                    if prepared is None:
                        continue
                    normalized_payload, media_type = prepared
                    converted.append(
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{media_type};base64,{normalized_payload}",
                                "detail": "auto",
                            },
                        }
                    )
                elif source.get("url"):
                    source_url = source.get("url")
                    if is_redacted_data_url_placeholder(source_url):
                        # Storage redaction replaced the bytes; replaying the
                        # placeholder makes the gateway parse it as a host and
                        # fail every turn. Restore from the part's own file
                        # reference, or drop the image rather than kill the turn.
                        source_url = restore_redacted_media_part_url(part)
                        if source_url is None:
                            logger.warning(
                                "[OpenAIFormatter] Dropping image part whose data URL was "
                                "redacted and whose bytes are gone: asset_ref=%s capture_path=%s",
                                part.get("asset_ref"),
                                part.get("capture_path"),
                            )
                            continue
                    if isinstance(source_url, str) and source_url.startswith("data:"):
                        prepared = self._prepare_provider_image_payload(source_url)
                        if prepared is None:
                            continue
                        normalized_payload, media_type = prepared
                        source_url = f"data:{media_type};base64,{normalized_payload}"
                    converted.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": source_url, "detail": "auto"},
                        }
                    )
                else:
                    logger.warning(f"Unknown image source format: {source}")

            elif part_type == "image_url":
                # OpenAI Chat image_url payloads are provider-facing.  Preserve only
                # provider-supported keys so internal attachment metadata such as
                # source_url/model_input_url never leaks into Chat Completions.
                image_payload = (
                    part.get("image_url", {})
                    if isinstance(part.get("image_url"), dict)
                    else {}
                )
                image_url = image_payload.get("url")
                if is_redacted_data_url_placeholder(image_url):
                    # Same defect as the source.url branch above, reached through a
                    # provider-facing image_url part. Measured 2026-12-09: session
                    # 0313278f stored {"image_url": {"url": "[data-url omitted
                    # (111042 chars)]"}} beside asset_ref and capture_path, and four
                    # consecutive turns died on the space inside the placeholder.
                    image_url = restore_redacted_media_part_url(part)
                    if image_url is None:
                        logger.warning(
                            "[OpenAIFormatter] Dropping image part whose data URL was "
                            "redacted and whose bytes are gone: asset_ref=%s capture_path=%s",
                            part.get("asset_ref"),
                            part.get("capture_path"),
                        )
                        continue
                if not isinstance(image_url, str) or not image_url.strip():
                    continue

                normalized_url = image_url.strip()
                if normalized_url.startswith("data:"):
                    prepared = self._prepare_provider_image_payload(normalized_url)
                    if prepared is None:
                        continue
                    normalized_payload, media_type = prepared
                    normalized_url = f"data:{media_type};base64,{normalized_payload}"

                normalized_image_payload: dict[str, Any] = {"url": normalized_url}
                detail = image_payload.get("detail")
                if self._preserve_tool_content_for_tool_role and not (
                    isinstance(detail, str) and detail.strip()
                ):
                    detail = part.get("detail")
                if isinstance(detail, str) and detail.strip():
                    normalized_image_payload["detail"] = detail.strip()
                converted.append({"type": "image_url", "image_url": normalized_image_payload})

            elif self._preserve_tool_content_for_tool_role and (
                part_type in {"inline_data", "video", "video_url", "input_video_reference", "audio", "audio_url", "input_audio"}
                or (part_type in {"file", "input_file"} and
                    (self._resolve_part_media_type_hint(part) or "").startswith(("audio/", "video/")))
            ):
                # Intermediate Responses pass: preserve media for transport admission.
                converted.append(part)

            elif part_type == "inline_data":
                data = self._resolve_inline_data_payload(part)
                media_type = (
                    self._resolve_inline_data_media_type(part)
                    or self._guess_file_media_type_from_reference(
                        self._resolve_part_filename(part)
                    )
                )

                if media_type and not media_type.startswith("image/"):
                    converted.append(
                        self._build_historical_attachment_block_part(
                            part=part,
                            text_type="text",
                            omitted_reason="unsupported_multimodal_format_for_openai_chat",
                            mime_type=media_type,
                            reference=data,
                        )
                    )
                    continue

                if not data:
                    logger.warning(f"inline_data with no data: {part}")
                    continue

                detected_image_media_type = detect_image_media_type_from_base64(data)
                if not media_type and not detected_image_media_type:
                    converted.append(
                        self._build_historical_attachment_block_part(
                            part=part,
                            text_type="text",
                            omitted_reason="unsupported_inline_data_format_for_openai_chat",
                            reference=data,
                        )
                    )
                    continue

                declared_media_type = part.get("mime_type") or part.get("mime") or media_type
                provider_value = data
                if isinstance(data, str) and not data.strip().startswith("data:"):
                    provider_value = f"data:{declared_media_type or 'image/jpeg'};base64,{data}"
                prepared = self._prepare_provider_image_payload(provider_value)
                if prepared is None:
                    continue
                normalized_payload, mime_type = prepared
                data_url = f"data:{mime_type};base64,{normalized_payload}"
                converted.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url, "detail": "auto"},
                    }
                )

            elif part_type in {"file", "input_file", "document"}:
                # Chat Completions has no file content part. Forwarding one makes
                # the provider reject the entire request (measured 2026-12-02:
                # "Unsupported chat content part type: 'file'"), which kills the
                # turn and every tool result in it. Keep the attachment identity
                # as text so the turn survives and the model still knows a file
                # was attached.
                # An OpenAI file part nests its payload under "file"; the shared
                # resolver only reads top-level keys, so lift the nested fields
                # here or the placeholder loses the filename and media type.
                nested_file = part.get("file") if isinstance(part.get("file"), dict) else {}
                converted.append(
                    self._build_historical_attachment_block_part(
                        part=part,
                        text_type="text",
                        omitted_reason="file_part_unsupported_for_chat_completions",
                        filename=(
                            part.get("filename")
                            or nested_file.get("filename")
                            or part.get("name")
                            or nested_file.get("name")
                        ),
                        mime_type=part.get("mime_type") or nested_file.get("mime_type"),
                        file_id=part.get("file_id") or nested_file.get("file_id"),
                        reference=(
                            nested_file.get("file_data")
                            or part.get("file_data")
                            or nested_file.get("file_url")
                            or part.get("file_url")
                        ),
                        payloads=(nested_file,) if nested_file else (),
                    )
                )

            elif part_type in {"video", "audio", "video_url", "audio_url", "input_video_reference"}:
                # Chat Completions has no video/audio content part. Measured
                # 2026-12-07 against a real endpoint: forwarding one returns
                # 400 "Unsupported chat content part type: 'video'|'audio'",
                # which kills the turn and every tool result in it. Keep the
                # media identity as text so the turn survives and the model
                # still knows media was produced and where it lives.
                source = part.get("source") if isinstance(part.get("source"), dict) else {}
                converted.append(
                    self._build_historical_attachment_block_part(
                        part=part,
                        text_type="text",
                        omitted_reason=f"{part_type}_part_unsupported_for_chat_completions",
                        filename=part.get("filename") or part.get("name") or source.get("filename"),
                        mime_type=part.get("mime_type") or source.get("media_type"),
                        reference=part.get("url") or source.get("url") or part.get("file_url"),
                    )
                )

            elif part_type in (
                "compaction",
                "web_search_call",
                "multi_agent_call",
                "multi_agent_call_output",
                "agent_message",
            ):
                # Responses validates and clones native items in original order.
                # Chat has already removed opaque state and projected public history.
                converted.append(dict(part))

            elif part_type in ["tool_use", "tool_result"]:
                # Anthropic 전용 타입은 스킵
                logger.debug(f"Skipping Anthropic-specific type '{part_type}'")
                continue

            else:
                # An unrecognised part type is not safe to forward: the provider
                # rejects the whole request and the turn is lost. Keep the type
                # visible in the log so the missing conversion gets added here
                # instead of being discovered as a 400 in the middle of a turn.
                logger.warning(
                    "[OpenAIFormatter] Forwarding unrecognised content part type %r to a Chat "
                    "Completions provider; add explicit handling if the provider rejects it",
                    part_type,
                )
                converted.append(part)

        return converted

    def format_tool_result_for_history(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
        is_error: bool = False,
    ) -> dict[str, Any]:
        """
        OpenAI: 개별 tool 메시지로 히스토리에 추가
        """
        result_content: str | list[dict[str, Any]]
        if is_error:
            if isinstance(content, list):
                # 리스트인 경우 텍스트 파트 추가
                result_content = [{"type": "text", "text": "Error: "}] + content
            else:
                result_content = f"Error: {content}"
        else:
            result_content = content

        return self.format_tool_message(tool_call_id, result_content, tool_name)

    def requires_batched_tool_results(self) -> bool:
        """OpenAI는 개별 tool 메시지 사용"""
        return False

    def format_tool_result_as_message(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """OpenAI: role="tool" 메시지 반환"""
        msg = self.format_tool_message(tool_call_id, content, tool_name)
        msg["role"] = "tool"
        return msg
