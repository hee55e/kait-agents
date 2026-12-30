"""Google provider prompt/message conversion helpers."""

import base64
import logging
from typing import Any

from google.genai import types as genai_types

from ....message import Message

logger = logging.getLogger(__name__)


class GoogleProviderPromptMixin:
    @staticmethod
    def _sanitize_blob_payload(blob_data: Any) -> dict[str, Any]:
        if not isinstance(blob_data, dict):
            return {}

        sanitized = dict(blob_data)
        sanitized.pop("display_name", None)
        sanitized.pop("displayName", None)
        return sanitized

    @staticmethod
    def _build_google_blob(blob_data: dict[str, Any], preferred_cls: Any = None) -> Any:
        blob_cls = preferred_cls or getattr(genai_types, "Blob", None)
        if blob_cls is None:
            raise TypeError("google.genai.types.Blob is required for Gemini blob payloads")
        return blob_cls(**blob_data)

    @staticmethod
    def _extract_google_call_id(payload: dict[str, Any]) -> str | None:
        for field_name in ("id", "call_id", "tool_use_id"):
            value = payload.get(field_name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _inject_google_call_id(kwargs: dict[str, Any], model_cls: Any, call_id: str | None) -> bool:
        if not isinstance(call_id, str) or not call_id.strip():
            return False

        model_fields = getattr(model_cls, "model_fields", None) or getattr(model_cls, "__fields__", {}) or {}
        for field_name in ("id", "call_id", "tool_use_id"):
            if field_name in model_fields:
                kwargs[field_name] = call_id.strip()
                return True
        return False

    @staticmethod
    def _extract_system_text_content(content: Any) -> str | None:
        if isinstance(content, str):
            text = content.strip()
            return text or None
        if isinstance(content, list):
            text_parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            merged = "\n".join(part for part in text_parts if isinstance(part, str) and part).strip()
            return merged or None
        if isinstance(content, dict):
            text_value = content.get("text")
            if isinstance(text_value, str):
                text = text_value.strip()
                return text or None
            return None
        if content is None:
            return None
        raise ValueError(
            f"Unsupported Gemini system content type: {type(content).__name__}. "
            "Automatic string serialization is disabled."
        )

    @staticmethod
    def _requires_no_prefilled_model_turn(model_name: str | None) -> bool:
        normalized = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-3.6-flash", "gemini-3.8-flash"))

    @staticmethod
    def _message_has_non_empty_turn_payload(message: Message) -> bool:
        if getattr(message, "tool_calls", None):
            return True
        if getattr(message, "role", None) == "tool" and getattr(message, "tool_call_id", None):
            return True

        content = getattr(message, "content", None)
        if content is None:
            return False
        if isinstance(content, str):
            return bool(content.strip())
        if isinstance(content, (list, tuple)):
            return any(GoogleProviderPromptMixin._content_part_has_payload(part) for part in content)
        if isinstance(content, dict):
            return GoogleProviderPromptMixin._content_part_has_payload(content)
        return bool(content)

    @staticmethod
    def _content_part_has_payload(part: Any) -> bool:
        if part is None:
            return False
        if isinstance(part, str):
            return bool(part.strip())
        if not isinstance(part, dict):
            return True

        text = part.get("text")
        if isinstance(text, str) and text.strip():
            return True
        for key, value in part.items():
            if key in {"type", "text"}:
                continue
            if value not in (None, "", [], {}):
                return True
        return False

    def _validate_no_prefilled_model_turn(self, messages: list[Message]) -> None:
        if not self._requires_no_prefilled_model_turn(getattr(self, "model", None)):
            return

        for message in reversed(messages):
            if getattr(message, "role", None) == "system":
                continue
            if not self._message_has_non_empty_turn_payload(message):
                continue
            if getattr(message, "role", None) == "assistant":
                raise ValueError(
                    f"{self.model} does not support prefilled model turns; "
                    "the last non-empty request turn must not be assistant/model."
                )
            return

    def _build_prompt(self, messages: list[Message]) -> tuple[Any, str | None]:
        """
        내부 메시지 객체를 Gemini 프롬프트 형식으로 변환합니다.
        시스템 프롬프트를 system_instruction 파라미터로 분리하여 반환합니다.

        Returns:
            Tuple[contents, system_instruction_text]
        """
        self._validate_no_prefilled_model_turn(messages)

        system_prompt_parts = []
        non_system_messages = []

        # 1. 시스템 프롬프트와 다른 메시지 분리
        for msg in messages:
            if msg.role == "system":
                system_text = self._extract_system_text_content(msg.content)
                if system_text:
                    system_prompt_parts.append(system_text)
            else:
                non_system_messages.append(msg)

        system_prompt_text = "\n".join(system_prompt_parts).strip() if system_prompt_parts else None

        # ✅ Optimization: If using explicit cached_content, skip sending system_instruction
        # because it's recommended to include instructions in the cache itself.
        if system_prompt_text and (
            self.config.get("cached_content") or self.config.get("caching", {}).get("cached_content")
        ):
            logger.info("[Gemini] skipping system_instruction since cached_content is active")
            system_prompt_text = None

        # 2. contents 생성 (시스템 프롬프트 없이)
        contents = self._build_contents_from_messages(non_system_messages)

        return contents, system_prompt_text

    def _build_contents_from_messages(self, non_system_messages: list[Message]) -> list[genai_types.Content]:
        """
        메시지 리스트를 Gemini Content 객체 리스트로 변환 using GoogleMessageFormatter
        """
        # 1. Formatter를 사용하여 Dict 리스트로 변환
        formatted_dicts = self.formatter.format_messages(non_system_messages)

        # 2. Dict -> genai_types.Content 객체 변환
        contents = []
        for content_dict in formatted_dicts:
            try:
                content_obj = self._dict_to_genai_content(content_dict)
                contents.append(content_obj)
            except Exception as e:
                logger.error(f"[Gemini Provider] Failed to convert dict to Content object: {e}")

        return contents

    @staticmethod
    def _extract_cacheable_file_refs_from_formatted_contents(
        formatted_contents: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        file_refs: list[dict[str, str]] = []
        for content_dict in formatted_contents or []:
            if not isinstance(content_dict, dict):
                continue
            for part_dict in content_dict.get("parts", []):
                if not isinstance(part_dict, dict):
                    continue
                file_data = part_dict.get("file_data")
                if not isinstance(file_data, dict):
                    continue

                file_uri = file_data.get("file_uri") or file_data.get("uri")
                mime_type = file_data.get("mime_type") or file_data.get("mimeType")
                if not isinstance(file_uri, str) or not file_uri.strip():
                    continue
                if not isinstance(mime_type, str) or not mime_type.strip():
                    continue

                normalized_ref = {
                    "file_uri": file_uri.strip(),
                    "mime_type": mime_type.strip(),
                }
                display_name = file_data.get("display_name") or file_data.get("displayName")
                if isinstance(display_name, str) and display_name.strip():
                    normalized_ref["display_name"] = display_name.strip()
                file_refs.append(normalized_ref)
        return file_refs

    def _extract_cacheable_file_refs_from_messages(self, messages: list[Message]) -> list[dict[str, str]]:
        user_messages = [msg for msg in messages if getattr(msg, "role", None) == "user"]
        if not user_messages:
            return []
        formatter = getattr(self, "formatter", None)
        if formatter is None:
            return []
        formatted_contents = formatter.format_messages(user_messages)
        return self._extract_cacheable_file_refs_from_formatted_contents(formatted_contents)

    @staticmethod
    def _strip_file_parts_from_prompt(contents: list[Any]) -> list[Any]:
        stripped_contents: list[Any] = []
        for content in contents or []:
            if isinstance(content, dict):
                parts = content.get("parts", [])
                kept_parts = [part for part in parts if not (isinstance(part, dict) and part.get("file_data"))]
                if kept_parts:
                    stripped_contents.append({**content, "parts": kept_parts})
                continue

            parts = getattr(content, "parts", None)
            role = getattr(content, "role", None)
            if not isinstance(parts, list):
                continue
            kept_parts = [part for part in parts if getattr(part, "file_data", None) is None]
            if kept_parts:
                stripped_contents.append(genai_types.Content(role=role, parts=kept_parts))

        return stripped_contents

    def _dict_to_genai_content(self, content_dict: dict[str, Any]) -> genai_types.Content:
        """Helper to convert dictionary to genai_types.Content object recursively."""
        parts = []
        for p_dict in content_dict.get("parts", []):
            try:
                # Handle complex nested objects -> convert Dict to Object
                # Formatter now produces snake_case keys compatible with SDK

                if "function_call" in p_dict:
                    fc = p_dict.pop("function_call")
                    fc_kwargs = {"name": fc["name"], "args": fc["args"]}
                    fc_id = self._extract_google_call_id(fc)
                    self._inject_google_call_id(fc_kwargs, genai_types.FunctionCall, fc_id)
                    p_dict["function_call"] = genai_types.FunctionCall(**fc_kwargs)

                if "function_response" in p_dict:
                    fr = p_dict.pop("function_response")
                    response_parts = fr.pop("parts", None)
                    fr_kwargs = {
                        "name": fr.get("name"),
                        "response": fr.get("response"),
                    }
                    fr_id = self._extract_google_call_id(fr)
                    self._inject_google_call_id(fr_kwargs, genai_types.FunctionResponse, fr_id)

                    if response_parts:
                        fr_part_cls = getattr(genai_types, "FunctionResponsePart", None)
                        fr_blob_cls = getattr(genai_types, "FunctionResponseBlob", None)
                        fr_parts = []
                        for part in response_parts:
                            if not isinstance(part, dict):
                                continue
                            if "inline_data" in part:
                                blob_data = self._sanitize_blob_payload(part.get("inline_data", {}))
                                blob = self._build_google_blob(blob_data, preferred_cls=fr_blob_cls)
                                if fr_part_cls:
                                    fr_parts.append(fr_part_cls(inline_data=blob))
                                else:
                                    fr_parts.append({"inline_data": blob_data})
                            else:
                                if fr_part_cls:
                                    fr_parts.append(fr_part_cls(**part))
                                else:
                                    fr_parts.append(part)

                        fr_fields = getattr(genai_types.FunctionResponse, "model_fields", None) or getattr(
                            genai_types.FunctionResponse, "__fields__", {}
                        )
                        if "parts" in fr_fields:
                            fr_kwargs["parts"] = fr_parts
                        else:
                            raise TypeError("google.genai.types.FunctionResponse must support parts for multimodal tool results")

                    p_dict["function_response"] = genai_types.FunctionResponse(**fr_kwargs)

                if "file_data" in p_dict:
                    fd_data = p_dict.pop("file_data")
                    p_dict["file_data"] = genai_types.FileData(**fd_data)

                if "inline_data" in p_dict:
                    id_data = self._sanitize_blob_payload(p_dict.pop("inline_data"))
                    p_dict["inline_data"] = self._build_google_blob(id_data)

                if "executable_code" in p_dict:
                    executable_code_data = p_dict.pop("executable_code")
                    executable_code_cls = getattr(genai_types, "ExecutableCode", None)
                    if executable_code_cls and isinstance(executable_code_data, dict):
                        p_dict["executable_code"] = executable_code_cls(**executable_code_data)
                    else:
                        p_dict["executable_code"] = executable_code_data

                if "code_execution_result" in p_dict:
                    result_data = p_dict.pop("code_execution_result")
                    result_cls = getattr(genai_types, "CodeExecutionResult", None)
                    if result_cls and isinstance(result_data, dict):
                        p_dict["code_execution_result"] = result_cls(**result_data)
                    else:
                        p_dict["code_execution_result"] = result_data

                thought_signature = p_dict.get("thought_signature")
                restore_string_signature = isinstance(thought_signature, str)
                if restore_string_signature:
                    # google.genai validates string signatures as base64 during Part init.
                    p_dict["thought_signature"] = base64.b64encode(
                        thought_signature.encode("utf-8")
                    ).decode("ascii")

                part = genai_types.Part(**p_dict)
                if restore_string_signature:
                    object.__setattr__(part, "thought_signature", thought_signature)
                parts.append(part)
            except Exception as e:
                logger.error(f"[Gemini] Failed to create Part from dict: {p_dict.keys()} - {e}")
                raise e

        if not parts:
            raise ValueError("Gemini Content requires at least one part")

        # Ensure role is set
        return genai_types.Content(role=content_dict["role"], parts=parts)

    def _convert_messages_for_api(self, messages: list[Message]) -> Any:
        """
        KAIT 메시지를 Gemini API 형식으로 변환

        Gemini는 _build_contents_from_messages()를 통해:
        - tool_use → FunctionCall: {"functionCall": {"name": "...", "args": {...}}}
        - tool_result → FunctionResponse: {"functionResponse": {"name": "...", "response": {...}}}
        형식으로 변환됨
        """
        return self._build_contents_from_messages(messages)
