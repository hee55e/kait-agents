"""
Google Gemini Message Formatter

Google Gemini API 및 Vertex AI를 위한 메시지 변환
"""

import base64
import json
import logging
import mimetypes
import uuid
from typing import Any

from kait_os_main.core.common.enums import ChunkType
from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.core.common.handlers.multimodal_parts.execution.image import (
    ImageNormalizationError,
    prepare_base64_image_for_provider,
)
from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload
from kait_os_main.core.common.tool_result_normalizer import materialize_tool_result_content
from kait_os_main.core.llm_direct.formatters.base import BaseMessageFormatter
from kait_os_main.core.llm_direct.message import Message
from kait_os_main.core.llm_direct.token_policies.google_media import (
    build_google_part_media_resolution,
    supports_google_part_media_resolution,
)

logger = logging.getLogger(__name__)


class GoogleMessageFormatter(BaseMessageFormatter):
    """
    Google Gemini 메시지 포맷터

    특이 사항:
    - tool 결과는 role="user", parts=[{functionResponse: {...}}]
    - name 필드 필수 (없으면 tool_call_id로 대체)
    - image는 inlineData 형식
    - Thinking Model 지원 (thought_signature 처리)
    """

    _SUPPORTED_IMAGE_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})

    _CAMEL_KEYS = {
        "function_call": "functionCall",
        "function_response": "functionResponse",
        "file_data": "fileData",
        "inline_data": "inlineData",
        "thought_signature": "thoughtSignature",
        "mime_type": "mimeType",
    }

    def __init__(
        self,
        model_name: str = "",
        api_version: str = "v1",
        *,
        key_style: str = "snake",
        signature_format: str = "bytes",
        force_thought_signature: bool | None = None,
        merge_consecutive_same_role: bool = False,
    ):
        super().__init__()
        self.model_name = model_name
        self.api_version = api_version
        self._tool_name_map: dict[str, str] = {}
        self._key_style = key_style
        self._signature_format = signature_format
        self._force_thought_signature = force_thought_signature
        self._merge_consecutive_same_role = merge_consecutive_same_role
        if self._merge_consecutive_same_role:
            logger.warning(
                "[Gemini Formatter] merge_consecutive_same_role is deprecated and ignored. "
                "Message boundaries are always preserved."
            )

    def _key(self, name: str) -> str:
        if self._key_style == "camel":
            return self._CAMEL_KEYS.get(name, name)
        return name

    def _prepare_image_inline_data(
        self,
        value: Any,
        *,
        declared_mime_type: Any = None,
        filename: str | None = None,
    ) -> dict[str, Any] | None:
        if isinstance(value, (bytes, bytearray, memoryview)):
            provider_value = base64.b64encode(bytes(value)).decode("ascii")
        elif isinstance(value, str):
            provider_value = value.strip()
        else:
            return None
        if not provider_value:
            return None
        if not provider_value.startswith("data:") and isinstance(declared_mime_type, str) and declared_mime_type.strip():
            provider_value = f"data:{declared_mime_type.strip()};base64,{provider_value}"
        try:
            payload, mime_type = prepare_base64_image_for_provider(
                provider_value,
                supported_mime_types=self._SUPPORTED_IMAGE_MEDIA_TYPES,
            )
        except ImageNormalizationError as exc:
            logger.warning("[Gemini Formatter] Dropping invalid provider-bound image: %s", exc)
            return None
        inline_part: dict[str, Any] = {
            self._key("mime_type"): mime_type,
            "data": payload,
        }
        if filename:
            inline_part["display_name"] = filename
        return inline_part

    def _is_thinking_model(self) -> bool:
        """Check if the current model is a thinking model that requires thought_signature."""
        if self._force_thought_signature is True:
            return True
        if self._force_thought_signature is False:
            return False
        # Provider의 THINKING_MODELS와 동일하게 관리하거나 주입받아야 함
        # 여기서는 단순화된 체크 사용 (실제 목록은 Provider나 Config에서 관리 권장)
        model_lower = self.model_name.lower()
        return "thinking" in model_lower or "gemini-3" in model_lower

    @staticmethod
    def _build_binary_placeholder(value: Any, *, label: str) -> str:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return f"[{label} omitted ({len(value)} bytes)]"
        if isinstance(value, str):
            compact = "".join(value.split())
            return f"[{label} omitted ({len(compact)} chars)]"
        return f"[{label} omitted]"

    def _sanitize_tool_result_part(self, item: dict[str, Any]) -> dict[str, Any]:
        sanitized = sanitize_multimodal_payload(item)
        if not isinstance(sanitized, dict):
            return {"type": "structured_payload", "payload": sanitized}

        part_type = str(item.get("type") or "").strip().lower()
        if part_type in {"inline_data", "audio", "video"} and "data" in item:
            sanitized["data"] = self._build_binary_placeholder(item.get("data"), label=part_type or "binary")
            return sanitized

        if part_type == "image":
            source_raw = item.get("source")
            source_sanitized = sanitized.get("source")
            if (
                isinstance(source_raw, dict)
                and isinstance(source_sanitized, dict)
                and str(source_raw.get("type") or "").lower() == "base64"
                and source_raw.get("data") is not None
            ):
                source_sanitized["data"] = self._build_binary_placeholder(
                    source_raw.get("data"),
                    label="image-base64",
                )
                sanitized["source"] = source_sanitized
            return sanitized

        if part_type == "image_url":
            image_url_raw = item.get("image_url")
            image_url_sanitized = sanitized.get("image_url")
            if (
                isinstance(image_url_raw, dict)
                and isinstance(image_url_sanitized, dict)
                and isinstance(image_url_raw.get("url"), str)
                and image_url_raw["url"].startswith("data:")
            ):
                image_url_sanitized["url"] = self._build_binary_placeholder(
                    image_url_raw["url"],
                    label="data-url",
                )
                sanitized["image_url"] = image_url_sanitized
            return sanitized

        if part_type == "file":
            raw_blob = (
                item.get("file_data")
                if isinstance(item.get("file_data"), str)
                else item.get("content_base64") or item.get("data") or item.get("content")
            )
            if isinstance(raw_blob, (bytes, bytearray, memoryview, str)):
                label = "file-base64" if isinstance(raw_blob, str) else "file-bytes"
                replacement = self._build_binary_placeholder(raw_blob, label=label)
                for key in ("file_data", "content_base64", "data", "content"):
                    if key in sanitized and isinstance(sanitized.get(key), (bytes, bytearray, memoryview, str)):
                        sanitized[key] = replacement
            return sanitized

        return sanitized

    @staticmethod
    def _resolve_part_filename(item: dict[str, Any], nested: dict[str, Any] | None = None) -> str | None:
        candidates = [
            item.get("filename"),
            item.get("file_name"),
            item.get("name"),
        ]
        if isinstance(nested, dict):
            candidates.extend(
                [
                    nested.get("display_name"),
                    nested.get("filename"),
                    nested.get("name"),
                ]
            )

        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return None

    @staticmethod
    def _resolve_file_mime_type(item: dict[str, Any], *, filename: str | None, parsed_mime: str | None = None) -> str:
        candidates = [
            item.get("mime_type"),
            item.get("mime"),
            item.get("content_type"),
            parsed_mime,
        ]
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

        if filename:
            guessed, _ = mimetypes.guess_type(filename)
            if guessed:
                return guessed

        return "application/octet-stream"

    def _build_file_part_payload(self, item: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        nested_file_data = item.get("file_data") if isinstance(item.get("file_data"), dict) else None
        filename = self._resolve_part_filename(item, nested=nested_file_data)

        file_uri = None
        direct_uri_candidates = [
            item.get("file_uri"),
            item.get("uri"),
            nested_file_data.get("file_uri") if nested_file_data else None,
            nested_file_data.get("uri") if nested_file_data else None,
        ]
        alias_uri_candidates = [
            item.get("file_url"),
            item.get("reference"),
            item.get("url"),
            nested_file_data.get("file_url") if nested_file_data else None,
            nested_file_data.get("reference") if nested_file_data else None,
            nested_file_data.get("url") if nested_file_data else None,
        ]
        for candidate in direct_uri_candidates:
            if isinstance(candidate, str) and candidate.strip():
                normalized_candidate = candidate.strip()
                if normalized_candidate.startswith("data:"):
                    continue
                file_uri = normalized_candidate
                break
        if not file_uri:
            for candidate in alias_uri_candidates:
                if isinstance(candidate, str) and candidate.strip():
                    normalized_candidate = candidate.strip()
                    if normalized_candidate.startswith(("https://", "http://")):
                        file_uri = normalized_candidate
                        break

        parsed_mime = None
        if nested_file_data:
            nested_mime = nested_file_data.get("mime_type")
            if isinstance(nested_mime, str) and nested_mime.strip():
                parsed_mime = nested_mime.strip()

        mime_type = self._resolve_file_mime_type(item, filename=filename, parsed_mime=parsed_mime)

        if file_uri:
            payload: dict[str, Any] = {
                self._key("mime_type"): mime_type,
                "file_uri": file_uri,
            }
            if filename:
                payload["display_name"] = filename
            return "file_data", payload

        inline_payload = None
        raw_inline = item.get("file_data")
        if isinstance(raw_inline, str) and raw_inline.strip():
            inline_payload = raw_inline.strip()
        else:
            for candidate in (item.get("content_base64"), item.get("data"), item.get("content")):
                if isinstance(candidate, str) and candidate.strip():
                    inline_payload = candidate.strip()
                    break

        if not inline_payload:
            return None, None

        data_url_mime, parsed_payload = parse_base64_data_url(inline_payload)
        if isinstance(parsed_payload, str) and parsed_payload.strip():
            inline_payload = parsed_payload.strip()
            mime_type = self._resolve_file_mime_type(item, filename=filename, parsed_mime=data_url_mime)

        if mime_type.lower().startswith("image/"):
            payload = self._prepare_image_inline_data(
                inline_payload,
                declared_mime_type=mime_type,
                filename=filename,
            )
            return ("inline_data", payload) if payload is not None else (None, None)

        payload = {
            self._key("mime_type"): mime_type,
            "data": inline_payload,
        }
        if filename:
            payload["display_name"] = filename
        return "inline_data", payload

    @staticmethod
    def _extract_tool_call_signature(tool_call: dict[str, Any]) -> Any:
        direct = tool_call.get("thought_signature")
        if direct is not None:
            return direct

        extra_content = tool_call.get("extra_content")
        if isinstance(extra_content, dict):
            google_extra = extra_content.get("google")
            if isinstance(google_extra, dict):
                nested = google_extra.get("thought_signature")
                if nested is not None:
                    return nested

        return None

    @staticmethod
    def _stable_tool_payload_signature(tool_name: Any, tool_payload: Any) -> str:
        normalized_name = str(tool_name or "").strip()
        if isinstance(tool_payload, dict):
            try:
                payload = json.dumps(tool_payload, sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError):
                payload = "{}"
        else:
            payload = ""
        return f"{normalized_name}:{payload}"

    @classmethod
    def _collect_embedded_tool_use_markers(cls, content_items: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
        embedded_ids: set[str] = set()
        embedded_signatures: set[str] = set()
        for item in content_items:
            if not isinstance(item, dict) or str(item.get("type") or "").strip().lower() != "tool_use":
                continue

            tool_use_id = item.get("id") or item.get("tool_use_id")
            if isinstance(tool_use_id, str) and tool_use_id.strip():
                embedded_ids.add(tool_use_id.strip())

            embedded_signatures.add(
                cls._stable_tool_payload_signature(item.get("name"), item.get("input", {}))
            )
        return embedded_ids, embedded_signatures

    @classmethod
    def _extract_tool_call_identity(cls, tool_call: dict[str, Any]) -> tuple[str | None, str]:
        tool_name = tool_call.get("name")
        tool_args = tool_call.get("args", {})

        if not tool_name and isinstance(tool_call.get("function"), dict):
            function_payload = tool_call["function"]
            tool_name = function_payload.get("name")
            arguments = function_payload.get("arguments")
            if isinstance(arguments, str):
                try:
                    tool_args = json.loads(arguments)
                except json.JSONDecodeError:
                    tool_args = {}
            elif arguments is not None:
                tool_args = arguments

        if not isinstance(tool_args, dict):
            tool_args = {}

        tool_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
        normalized_id = str(tool_id).strip() if isinstance(tool_id, str) and tool_id.strip() else None
        return normalized_id, cls._stable_tool_payload_signature(tool_name, tool_args)

    def format_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        """
        전체 메시지 히스토리를 Gemini Content Dict 형식으로 변환

        Returns:
            List[Dict]: genai_types.Content로 변환 가능한 딕셔너리 리스트
        """
        history_contents = []
        debug_refs: list[dict[str, Any]] = []
        self._tool_name_map = {}  # Reset map

        for msg in messages:
            # 1. Role Mapping
            role = msg.role
            if role == "assistant":
                role = "model"
            elif role in ("tool", "function"):
                role = "user"
            # OpenAI style 'tool' and deprecated 'function' roles map to 'user' in Gemini GenAI SDK

            # 2. Parts Construction
            parts = []

            # 2-A. Tool Message (functionResponse + Multimodal)
            if msg.role == "tool":
                tool_name = msg.name or msg.tool_call_id or "unknown_function"
                tool_call_id = str(msg.tool_call_id).strip() if getattr(msg, "tool_call_id", None) else None

                # tool_call_id로 이름 찾기 시도
                if msg.tool_call_id and msg.tool_call_id in self._tool_name_map:
                    tool_name = self._tool_name_map[msg.tool_call_id]

                result_payload, response_parts = self._extract_tool_response_parts(msg.content)

                function_response = {
                    "name": tool_name,
                    "response": {"result": result_payload},
                }
                if tool_call_id:
                    function_response["id"] = tool_call_id
                if response_parts:
                    function_response["parts"] = response_parts

                # functionResponse Part는 반드시 하나 존재해야 함
                parts.append({self._key("function_response"): function_response})

            # 2-B. User/Assistant Message
            # 2-B. User/Assistant Message
            else:
                # Content List 추출
                content_items = []
                if isinstance(msg.content, list):
                    content_items.extend(msg.content)
                elif isinstance(msg.content, str):
                    if msg.content:
                        content_items.append({"type": "text", "text": msg.content})
                elif isinstance(msg.content, dict):
                    embedded_content = msg.content.get("content")
                    if isinstance(embedded_content, list):
                        content_items.extend(embedded_content)
                    elif isinstance(msg.content.get("text"), str):
                        content_items.append({"type": "text", "text": msg.content.get("text", "")})
                    else:
                        raise ValueError(
                            "Gemini message content dict must provide 'content' list or string 'text'; "
                            "automatic serialization is disabled."
                        )
                elif msg.content is not None:
                    raise ValueError(
                        f"Gemini message content type {type(msg.content).__name__} is not supported; "
                        "automatic serialization is disabled."
                    )

                embedded_tool_ids, embedded_tool_signatures = self._collect_embedded_tool_use_markers(content_items)

                # Process Content Items -> Parts
                for item in content_items:
                    part = self._convert_content_item_to_part(item, None)
                    if part:
                        parts.append(part)

                # Process Tool Calls (Assistant only)
                if msg.role == "assistant" and msg.tool_calls:
                    for tool_call in msg.tool_calls:
                        tool_call_id, tool_call_signature = self._extract_tool_call_identity(tool_call)
                        if (tool_call_id and tool_call_id in embedded_tool_ids) or (
                            tool_call_signature in embedded_tool_signatures
                        ):
                            logger.debug(
                                "[Gemini Formatter] Skip duplicate assistant tool_call already embedded in content: %s",
                                tool_call_id or tool_call_signature,
                            )
                            continue
                        tc_part = self._convert_tool_call_to_part(tool_call, None)
                        if tc_part:
                            parts.append(tc_part)

            if parts:
                # Preserve original turn boundaries 1:1 and fail loud on
                # invalid Gemini function-call history instead of mutating it.
                history_contents.append({"role": role, "parts": parts})
                debug_refs.append(self._build_turn_debug_ref(msg=msg, role=role, parts=parts))

        self._validate_gemini_turn_sequence(history_contents, debug_refs=debug_refs)
        return history_contents

    @staticmethod
    def _content_has_function_call(content: dict[str, Any]) -> bool:
        parts = content.get("parts")
        if not isinstance(parts, list):
            return False
        return any(isinstance(part, dict) and "function_call" in part for part in parts)

    @staticmethod
    def _content_has_function_response(content: dict[str, Any]) -> bool:
        parts = content.get("parts")
        if not isinstance(parts, list):
            return False
        return any(isinstance(part, dict) and "function_response" in part for part in parts)

    @classmethod
    def _extract_function_call_ids(cls, content: dict[str, Any]) -> set[str]:
        parts = content.get("parts")
        if not isinstance(parts, list):
            return set()
        ids: set[str] = set()
        for part in parts:
            if not isinstance(part, dict):
                continue
            function_call = part.get("function_call")
            if not isinstance(function_call, dict):
                continue
            call_id = function_call.get("id")
            if isinstance(call_id, str) and call_id.strip():
                ids.add(call_id.strip())
        return ids

    @classmethod
    def _extract_function_response_ids(cls, content: dict[str, Any]) -> set[str]:
        parts = content.get("parts")
        if not isinstance(parts, list):
            return set()
        ids: set[str] = set()
        for part in parts:
            if not isinstance(part, dict):
                continue
            function_response = part.get("function_response")
            if not isinstance(function_response, dict):
                continue
            response_id = function_response.get("id")
            if isinstance(response_id, str) and response_id.strip():
                ids.add(response_id.strip())
        return ids

    @classmethod
    def _build_turn_debug_ref(cls, *, msg: Message, role: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
        metadata = msg.metadata if isinstance(msg.metadata, dict) else {}
        text_preview = ""
        for part in parts:
            if not isinstance(part, dict):
                continue
            text_value = part.get("text")
            if isinstance(text_value, str) and text_value.strip():
                text_preview = text_value.strip()[:40]
                break
        return {
            "role": role,
            "history_message_order": metadata.get("history_message_order"),
            "history_message_id": metadata.get("history_message_id"),
            "tool_call_id": getattr(msg, "tool_call_id", None),
            "tool_call_ids": [
                str(tool_call.get("id") or tool_call.get("tool_use_id") or "").strip()
                for tool_call in (msg.tool_calls or [])
                if isinstance(tool_call, dict)
            ],
            "has_function_call": cls._content_has_function_call({"parts": parts}),
            "has_function_response": cls._content_has_function_response({"parts": parts}),
            "text_preview": text_preview,
        }

    @staticmethod
    def _render_turn_debug_window(debug_refs: list[dict[str, Any]] | None, *, center_idx: int) -> str:
        if not debug_refs:
            return ""

        start = max(0, center_idx - 2)
        end = min(len(debug_refs), center_idx + 3)
        labels: list[str] = []
        for idx in range(start, end):
            ref = debug_refs[idx] if idx < len(debug_refs) else {}
            role = str(ref.get("role") or "unknown")
            order = ref.get("history_message_order")
            message_id = ref.get("history_message_id")
            tool_call_id = ref.get("tool_call_id")
            tool_call_ids = [tid for tid in (ref.get("tool_call_ids") or []) if tid]
            flags: list[str] = []
            if ref.get("has_function_call"):
                flags.append("fc")
            if ref.get("has_function_response"):
                flags.append("fr")
            if tool_call_id:
                flags.append(f"tool={tool_call_id}")
            if tool_call_ids:
                flags.append(f"calls={','.join(tool_call_ids)}")
            text_preview = str(ref.get("text_preview") or "").strip()
            if text_preview:
                flags.append(f"text={text_preview!r}")
            label = f"{idx}:{role}"
            if order is not None:
                label += f"@{order}"
            if message_id:
                label += f"#{str(message_id)[:8]}"
            if flags:
                label += f"[{' | '.join(flags)}]"
            labels.append(label)
        return " ; ".join(labels)

    @classmethod
    def _validate_gemini_turn_sequence(
        cls,
        history_contents: list[dict[str, Any]],
        *,
        debug_refs: list[dict[str, Any]] | None = None,
    ) -> None:
        if not history_contents:
            return

        pending_function_call_ids: set[str] = set()
        pending_anonymous_function_call = False
        pending_function_call_idx: int | None = None

        def _clear_pending() -> None:
            nonlocal pending_function_call_ids
            nonlocal pending_anonymous_function_call
            nonlocal pending_function_call_idx
            pending_function_call_ids = set()
            pending_anonymous_function_call = False
            pending_function_call_idx = None

        for idx, content in enumerate(history_contents):
            role = str(content.get("role") or "").strip().lower()
            has_function_call = cls._content_has_function_call(content)
            has_function_response = cls._content_has_function_response(content)
            previous = history_contents[idx - 1] if idx > 0 else None
            previous_role = str(previous.get("role") or "").strip().lower() if isinstance(previous, dict) else None

            if pending_function_call_idx is not None and not (role == "user" and has_function_response):
                debug_window = cls._render_turn_debug_window(debug_refs, center_idx=idx)
                raise ValueError(
                    "Gemini function-call history is invalid: unresolved function_call block "
                    f"at index={pending_function_call_idx} before index={idx} (role={role or 'none'})"
                    + (f" | turns={debug_window}" if debug_window else "")
                )

            if role == "model" and has_function_call:
                if previous_role != "user":
                    debug_window = cls._render_turn_debug_window(debug_refs, center_idx=idx)
                    raise ValueError(
                        "Gemini function-call history is invalid: orphan function_call turn "
                        f"at index={idx} (previous_role={previous_role or 'none'})"
                        + (f" | turns={debug_window}" if debug_window else "")
                    )
                pending_function_call_idx = idx
                pending_function_call_ids = cls._extract_function_call_ids(content)
                pending_anonymous_function_call = not pending_function_call_ids
                continue

            if role == "user" and has_function_response:
                previous_has_function_call = (
                    isinstance(previous, dict)
                    and str(previous.get("role") or "").strip().lower() == "model"
                    and cls._content_has_function_call(previous)
                )
                if not previous_has_function_call and not pending_function_call_ids and not pending_anonymous_function_call:
                    debug_window = cls._render_turn_debug_window(debug_refs, center_idx=idx)
                    raise ValueError(
                        "Gemini function-call history is invalid: orphan function_response turn "
                        f"at index={idx}"
                        + (f" | turns={debug_window}" if debug_window else "")
                    )

                response_ids = cls._extract_function_response_ids(content)
                if pending_function_call_ids:
                    if response_ids:
                        pending_function_call_ids.difference_update(response_ids)
                    else:
                        pending_function_call_ids.clear()
                pending_anonymous_function_call = False
                if not pending_function_call_ids:
                    pending_function_call_idx = None
                continue

            if role in {"user", "model"}:
                _clear_pending()
        if pending_function_call_idx is not None:
            debug_window = cls._render_turn_debug_window(debug_refs, center_idx=pending_function_call_idx)
            raise ValueError(
                "Gemini function-call history is invalid: unresolved function_call block "
                f"at index={pending_function_call_idx} at end of history"
                + (f" | turns={debug_window}" if debug_window else "")
            )

    def _extract_tool_response_parts(
        self,
        tool_content: Any,
    ) -> tuple[Any, list[dict[str, Any]]]:
        """Tool 결과를 구조 payload + 멀티모달 파트로 분리"""
        text_result_parts: list[str] = []
        response_parts: list[dict[str, Any]] = []

        if isinstance(tool_content, dict):
            lifted_tool_content = materialize_tool_result_content(tool_content)
            if isinstance(lifted_tool_content, list):
                structured_result, _sanitized_parts = self._extract_tool_response_parts(lifted_tool_content)
                raw_lifted_tool_content = materialize_tool_result_content(tool_content, sanitize_payloads=False)
                if isinstance(raw_lifted_tool_content, list):
                    _raw_result, response_parts = self._extract_tool_response_parts(raw_lifted_tool_content)
                    return structured_result, response_parts
                return structured_result, _sanitized_parts
            if isinstance(lifted_tool_content, dict):
                tool_content = lifted_tool_content

        if isinstance(tool_content, list):
            normalized_parts: list[Any] = []
            for item in tool_content:
                if isinstance(item, dict):
                    response_item = item
                    normalized_item = materialize_tool_result_content(item)
                    raw_normalized_item = materialize_tool_result_content(item, sanitize_payloads=False)
                    if (
                        isinstance(raw_normalized_item, list)
                        and len(raw_normalized_item) == 1
                        and isinstance(raw_normalized_item[0], dict)
                    ):
                        response_item = raw_normalized_item[0]
                    elif isinstance(raw_normalized_item, dict):
                        response_item = raw_normalized_item
                    if (
                        isinstance(normalized_item, list)
                        and len(normalized_item) == 1
                        and isinstance(normalized_item[0], dict)
                    ):
                        item = normalized_item[0]
                    elif isinstance(normalized_item, dict):
                        item = normalized_item
                    sanitized_item = self._sanitize_tool_result_part(item)
                    normalized_parts.append(sanitized_item)
                    part_type = response_item.get("type")
                    if part_type == "text":
                        text_result_parts.append(response_item.get("text", ""))
                    elif part_type == "inline_data":
                        declared_mime_type = response_item.get("mime_type", "")
                        filename = self._resolve_part_filename(response_item)
                        if str(declared_mime_type).strip().lower().startswith("image/"):
                            inline_part = self._prepare_image_inline_data(
                                response_item.get("data", ""),
                                declared_mime_type=declared_mime_type,
                                filename=filename,
                            )
                            if inline_part is not None:
                                response_parts.append({self._key("inline_data"): inline_part})
                        else:
                            inline_part = {
                                self._key("mime_type"): declared_mime_type,
                                "data": response_item.get("data", ""),
                            }
                            if filename:
                                inline_part["display_name"] = filename
                            response_parts.append({self._key("inline_data"): inline_part})
                    elif part_type == "image":
                        source = response_item.get("source", {})
                        if source.get("type") == "base64" and source.get("data"):
                            inline_part = self._prepare_image_inline_data(
                                source.get("data", ""),
                                declared_mime_type=source.get("media_type", "image/jpeg"),
                                filename=self._resolve_part_filename(response_item, nested=source),
                            )
                            if inline_part is not None:
                                response_parts.append({self._key("inline_data"): inline_part})
                        elif source.get("url"):
                            text_result_parts.append(f"[image_url] {source.get('url')}")
                    elif part_type == "image_url":
                        image_url_data = response_item.get("image_url", {})
                        url = image_url_data.get("url", "")
                        if url.startswith("data:"):
                            inline_part = self._prepare_image_inline_data(
                                url,
                                filename=self._resolve_part_filename(response_item, nested=image_url_data),
                            )
                            if inline_part is not None:
                                response_parts.append({self._key("inline_data"): inline_part})
                        else:
                            text_result_parts.append(f"[image_url] {url}")
                    elif part_type == "file":
                        payload_kind, payload = self._build_file_part_payload(response_item)
                        if payload_kind == "inline_data" and isinstance(payload, dict):
                            response_parts.append({self._key("inline_data"): payload})
                        elif payload_kind == "file_data" and isinstance(payload, dict):
                            text_result_parts.append(f"[file_uri] {payload.get('file_uri', '')}")
                        else:
                            continue
                    else:
                        continue
                else:
                    sanitized_item = sanitize_multimodal_payload(item)
                    normalized_parts.append(sanitized_item)
                    continue
            text_result = "\n".join([t for t in text_result_parts if t]).strip()
            structured_result: dict[str, Any] = {"content": normalized_parts}
            if text_result:
                structured_result["text"] = text_result
            return structured_result, response_parts

        if isinstance(tool_content, dict):
            sanitized_dict = sanitize_multimodal_payload(tool_content)
            if not isinstance(sanitized_dict, dict):
                return sanitized_dict, response_parts

            embedded_content = tool_content.get("content")
            if isinstance(embedded_content, list):
                embedded_payload, embedded_parts = self._extract_tool_response_parts(embedded_content)
                if isinstance(embedded_payload, dict):
                    normalized_embedded_content = embedded_payload.get("content")
                    if isinstance(normalized_embedded_content, list):
                        sanitized_dict["content"] = normalized_embedded_content
                    embedded_text = embedded_payload.get("text")
                    if isinstance(embedded_text, str) and embedded_text.strip() and not sanitized_dict.get("text"):
                        sanitized_dict["text"] = embedded_text
                return sanitized_dict, embedded_parts

            return sanitized_dict, response_parts

        if tool_content is None:
            return "", response_parts

        if isinstance(tool_content, str):
            materialized_tool_content = materialize_tool_result_content(tool_content)
            if not isinstance(materialized_tool_content, str):
                return self._extract_tool_response_parts(materialized_tool_content)
            return materialized_tool_content, response_parts

        if isinstance(tool_content, (int, float, bool)):
            return tool_content, response_parts

        raise ValueError(
            f"Gemini tool_result payload type {type(tool_content).__name__} is not supported; "
            "automatic serialization is disabled."
        )

    def _convert_content_item_to_part(self, item: dict[str, Any], signature: str | None) -> dict[str, Any] | None:
        """단일 콘텐츠 아이템을 Gemini Part Dict로 변환"""
        part_type = item.get("type")
        part = {}

        # 1. Text (unchanged)
        if part_type == "text":
            text = item.get("text", "")
            thought_sig = item.get("thought_signature") or signature
            if not text and not thought_sig:
                return None
            part["text"] = text
            self._inject_signature(part, thought_sig)

        # 2. Thinking (unchanged)
        elif part_type == ChunkType.THINKING.value:
            text = item.get("text") or item.get("thinking") or item.get("content") or ""
            thought_sig = item.get("thought_signature") or signature
            if not text and not thought_sig:
                return None
            part["text"] = text
            # Gemini history replay expects thought summaries to remain explicit
            # thought parts rather than plain text with an attached signature.
            part["thought"] = True
            self._inject_signature(part, thought_sig)

        # 3. Image payloads
        elif part_type == "image":
            source = item.get("source", {})
            if not isinstance(source, dict):
                return None
            if source.get("type") == "base64":
                inline_part = self._prepare_image_inline_data(
                    source.get("data", ""),
                    declared_mime_type=source.get("media_type", "image/jpeg"),
                    filename=self._resolve_part_filename(item, nested=source),
                )
                if inline_part is None:
                    return None
                part[self._key("inline_data")] = inline_part
                self._inject_media_resolution(part, item)
                self._inject_signature(part, item.get("thought_signature") or signature)
            elif isinstance(source.get("url"), str) and source.get("url", "").startswith("data:"):
                inline_part = self._prepare_image_inline_data(
                    source.get("url"),
                    filename=self._resolve_part_filename(item, nested=source),
                )
                if inline_part is None:
                    return None
                part[self._key("inline_data")] = inline_part
                self._inject_media_resolution(part, item)
                self._inject_signature(part, item.get("thought_signature") or signature)
            else:
                return None

        elif part_type == "image_url":
            source = item.get("image_url", {})
            url = source.get("url", "")

            if url.startswith("data:"):
                inline_part = self._prepare_image_inline_data(
                    url,
                    filename=self._resolve_part_filename(item, nested=source),
                )
                if inline_part is None:
                    return None
                part[self._key("inline_data")] = inline_part
                self._inject_media_resolution(part, item)
                self._inject_signature(part, item.get("thought_signature") or signature)
            elif url.startswith("/api/v1/static/gemini_images/"):
                # Local Gemini image - load from temp directory
                try:
                    filename = url.split("/")[-1]
                    import tempfile
                    from pathlib import Path

                    filepath = Path(tempfile.gettempdir()) / "kait_gemini_images" / filename

                    if filepath.exists():
                        with open(filepath, "rb") as f:
                            img_data = f.read()
                            # Convert bytes to base64 string for Formatter output (Provider will use Blob)
                            # Actually, google-genai Blob accepts bytes or base64?
                            # If we use `inline_data` dict for `genai_types.Blob`, it expects 'data' to be bytes usually?
                            # Let's check: Provider used `data=img_data` (bytes).
                            # Formatter returns Dict. Provider does `Blob(**d['inline_data'])`.
                            # So `d['inline_data']['data']` should be bytes.
                            b64_data_or_bytes = img_data

                        ext = filepath.suffix.lower()
                        mime_map = {
                            ".jpg": "image/jpeg",
                            ".jpeg": "image/jpeg",
                            ".png": "image/png",
                            ".gif": "image/gif",
                            ".webp": "image/webp",
                        }
                        inline_part = self._prepare_image_inline_data(
                            b64_data_or_bytes,
                            declared_mime_type=mime_map.get(ext, "image/jpeg"),
                            filename=filename,
                        )
                        if inline_part is None:
                            return None
                        part[self._key("inline_data")] = inline_part
                        self._inject_media_resolution(part, item)
                        self._inject_signature(part, item.get("thought_signature") or signature)
                    else:
                        logger.warning(f"Local image file not found: {filepath}")
                        return None
                except Exception as e:
                    logger.warning(f"Failed to load local image: {e}")
                    return None
            else:
                logger.warning(f"Unsupported image URL format: {url[:50]}...")
                return None

        # 4. Inline Data
        elif part_type == "inline_data":
            declared_mime_type = item.get("mime_type", "")
            if str(declared_mime_type).strip().lower().startswith("image/"):
                inline_part = self._prepare_image_inline_data(
                    item.get("data", ""),
                    declared_mime_type=declared_mime_type,
                    filename=self._resolve_part_filename(item),
                )
                if inline_part is None:
                    return None
                part[self._key("inline_data")] = inline_part
            else:
                part[self._key("inline_data")] = {
                    self._key("mime_type"): declared_mime_type,
                    "data": item.get("data", ""),
                }
            self._inject_media_resolution(part, item)
            self._inject_signature(part, item.get("thought_signature") or signature)

        elif part_type == "executable_code":
            code = item.get("code", "")
            language = item.get("language")
            if not code:
                return None
            executable_code = {"code": code}
            if isinstance(language, str) and language.strip():
                executable_code["language"] = language.strip()
            part["executable_code"] = executable_code
            self._inject_signature(part, item.get("thought_signature") or signature)

        elif part_type == "code_execution_result":
            output = item.get("output", "")
            outcome = item.get("outcome")
            if not output and not outcome:
                return None
            result_payload = {"output": output}
            if isinstance(outcome, str) and outcome.strip():
                result_payload["outcome"] = outcome.strip()
            part["code_execution_result"] = result_payload
            self._inject_signature(part, item.get("thought_signature") or signature)

        # 5. Tool Use
        elif part_type == "tool_use":
            tool_use_id = item.get("id") or item.get("tool_use_id")
            function_call = {"name": item.get("name"), "args": item.get("input", {})}
            if tool_use_id:
                function_call["id"] = tool_use_id
            part[self._key("function_call")] = function_call
            # Update map...
            tid = tool_use_id
            if tid:
                self._tool_name_map[tid] = item.get("name")

            self._inject_signature(part, item.get("thought_signature") or signature)

        # 6. Tool Result
        elif part_type == "tool_result":
            tid = item.get("tool_use_id") or item.get("id")
            tool_name = self._tool_name_map.get(tid, "unknown_function")
            result_payload, response_parts = self._extract_tool_response_parts(item.get("content", ""))
            function_response = {"name": tool_name, "response": {"result": result_payload}}
            if response_parts:
                function_response["parts"] = response_parts
            if tid:
                function_response["id"] = tid
            part[self._key("function_response")] = function_response

        elif part_type == "file":
            payload_kind, payload = self._build_file_part_payload(item)
            if not payload_kind or not payload:
                return None
            part[payload_kind] = payload
            self._inject_media_resolution(part, item)
            self._inject_signature(part, item.get("thought_signature") or signature)

        else:
            return None

        return part

    def _convert_tool_call_to_part(self, tool_call: dict[str, Any], signature: str | None) -> dict[str, Any]:
        """Tool Call을 Gemini Part로 변환"""
        tool_name = tool_call.get("name")
        tool_args = tool_call.get("args", {})

        # Handle OpenAI format (nested function dict)
        if not tool_name and "function" in tool_call:
            func = tool_call["function"]
            tool_name = func.get("name")
            args_raw = func.get("arguments")
            if args_raw:
                if isinstance(args_raw, str):
                    try:
                        tool_args = json.loads(args_raw)
                    except json.JSONDecodeError:
                        tool_args = {}  # Or keep as string? Gemini expects object.
                else:
                    tool_args = args_raw

        tool_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")

        if tool_id and tool_name:
            self._tool_name_map[tool_id] = tool_name

        if not tool_name:
            logger.warning(f"Tool call missing name: {tool_call}")
            tool_name = "unknown_function"

        function_call = {"name": tool_name, "args": tool_args if isinstance(tool_args, dict) else {}}
        if tool_id:
            function_call["id"] = tool_id
        part = {self._key("function_call"): function_call}
        self._inject_signature(part, self._extract_tool_call_signature(tool_call) or signature)
        return part

    def _inject_signature(self, part: dict[str, Any], signature: str | bytes | None) -> None:
        """Inject thought_signature into the part if available."""
        if signature:
            key = self._key("thought_signature")
            if self._signature_format == "string":
                if isinstance(signature, bytes):
                    # REST-style thought signatures are opaque base64 text.
                    # Decoding arbitrary bytes as UTF-8 can silently discard
                    # provider-owned replay bytes and corrupt the next turn.
                    part[key] = base64.b64encode(signature).decode("ascii")
                else:
                    part[key] = signature
                return

            # SDK expects bytes for thought_signature
            if signature in ["skip_thought_signature_validator", "context_engineering_is_the_way_to_go"]:
                part[key] = signature.encode("utf-8")
            elif isinstance(signature, str):
                try:
                    decoded = base64.b64decode(signature, validate=True)
                    if base64.b64encode(decoded).decode("ascii") != signature:
                        raise ValueError("non-canonical base64 thought signature")
                    part[key] = decoded
                except Exception:
                    # Compatibility strings are preserved byte-for-byte.  A
                    # malformed base64-looking value must not decode to the
                    # same opaque signature as a different string.
                    part[key] = signature.encode("utf-8")
            else:
                part[key] = signature

    def _inject_media_resolution(self, part: dict[str, Any], item: dict[str, Any]) -> None:
        """Inject media_resolution if present."""
        raw_resolution = item.get("media_resolution")
        if raw_resolution is None:
            raw_resolution = item.get("mediaResolution")
        if raw_resolution is None:
            return

        if not supports_google_part_media_resolution(self.model_name, self.api_version):
            logger.debug(
                "[Gemini Formatter] Ignoring per-part media_resolution for model=%s api_version=%s",
                self.model_name,
                self.api_version,
            )
            return

        resolution_payload = build_google_part_media_resolution(raw_resolution)
        if resolution_payload is None:
            logger.warning("[Gemini Formatter] Invalid per-part media_resolution '%s', ignoring", raw_resolution)
            return

        part["media_resolution"] = resolution_payload

    def format_tool_message(
        self,
        tool_call_id: str,
        content: Any,
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """단일 도구 메시지 포맷팅"""
        resolved_name = tool_name or tool_call_id or "unknown_function"
        result_payload, response_parts = self._extract_tool_response_parts(content)
        function_response = {
            "name": resolved_name,
            "response": {"result": result_payload},
        }
        if tool_call_id:
            function_response["id"] = tool_call_id
        if response_parts:
            function_response["parts"] = response_parts
        return {"role": "user", "parts": [{self._key("function_response"): function_response}]}

    def ensure_unique_tool_call_ids(
        self,
        messages: list[Any],
        tool_calls: list[dict[str, Any]],
        ai_message: Any | None = None,
    ) -> None:
        """Ensure tool_call IDs exist (Gemini/Antigravity need stable IDs for mapping)."""
        if not tool_calls:
            return
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            if not tool_call.get("id"):
                tool_call["id"] = str(uuid.uuid4())

    def format_tool_calls(self, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Gemini tool_calls → function_call parts"""
        return [self._convert_tool_call_to_part(tc, None) for tc in tool_calls]

    def format_content(self, content: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Gemini content → parts"""
        parts = []
        for item in content:
            part = self._convert_content_item_to_part(item, None)
            if part:
                parts.append(part)
        return parts

    def requires_batched_tool_results(self):
        return False

    def format_tool_result_for_history(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
        is_error: bool = False,
    ) -> dict[str, Any]:
        return self.format_tool_message(tool_call_id, content, tool_name)
