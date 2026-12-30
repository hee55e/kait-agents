"""Google provider Interactions API helpers."""

import asyncio
import logging
import mimetypes
import time
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.error_payload import normalize_raw_error_snapshot
from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.utils.json_utils import to_json_compatible

from ....message import Message
from .config_tools import GoogleProviderConfigToolsMixin

logger = logging.getLogger(__name__)


class GoogleInteractionError(RuntimeError):
    def __init__(self, message: str, *, interaction: Any, error: Any) -> None:
        super().__init__(message)
        self.body = {
            "error": to_json_compatible(error),
            "interaction": to_json_compatible(interaction),
        }
        self.status = getattr(interaction, "status", None)


class GoogleProviderInteractionMixin:
    _INTERACTION_THINKING_SUMMARIES_VALUES = {"auto", "none"}
    _GOOGLE_TRANSPORT_VALUES = {"interactions", "generate_content", "auto"}
    _INTERACTIONS_AGENT_MARKERS = ("deep-research", "antigravity")
    _INTERACTIONS_SDK_MIN_MAJOR = 2

    def _google_transport_config(self) -> dict[str, Any]:
        if not isinstance(getattr(self, "config", None), dict):
            return {}
        interaction_cfg = self.config.get("interactions")
        if isinstance(interaction_cfg, dict):
            return interaction_cfg
        nested_config = self.config.get("config")
        if isinstance(nested_config, dict):
            nested_interaction_cfg = nested_config.get("interactions")
            if isinstance(nested_interaction_cfg, dict):
                return nested_interaction_cfg
        return {}

    def _resolve_google_transport(self) -> str:
        """Resolve Google provider transport.

        Interactions is the GA/recommended default for Google LLM Direct. The
        legacy generateContent path remains available by explicitly setting
        google_transport='generate_content'. 'auto' is kept as the old heuristic
        compatibility mode for callers that intentionally want legacy routing.
        """
        if not isinstance(getattr(self, "config", None), dict):
            return self._default_google_transport()

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}
        interaction_cfg = self._google_transport_config()

        for candidate in (
            interaction_cfg.get("mode"),
            self.config.get("google_transport"),
            nested_config.get("google_transport"),
        ):
            if not isinstance(candidate, str):
                continue
            normalized = candidate.strip().lower().replace("-", "_")
            if normalized == "generatecontent":
                normalized = "generate_content"
            if normalized in self._GOOGLE_TRANSPORT_VALUES:
                return normalized
            if normalized:
                logger.warning(
                    "[Gemini] Ignoring unsupported google_transport=%r (expected interactions|generate_content|auto)",
                    candidate,
                )

        return self._default_google_transport()

    @staticmethod
    def _installed_google_genai_major() -> int | None:
        """Installed google-genai major version, or None when it cannot be read.

        Google retired the pre-2.0 Interactions request schema: the API answers
        400 invalid_request "The legacy Interactions API schema is no longer
        supported" (2026-12-18 02:38Z, runtime venv carrying 1.75.0 while
        requirements.txt pins 3.7.0). A drifted venv that still holds a 1.x SDK
        cannot use the Interactions transport at all.
        """
        try:
            from importlib.metadata import PackageNotFoundError
            from importlib.metadata import version as distribution_version
        except Exception:
            return None
        try:
            raw = distribution_version("google-genai")
        except PackageNotFoundError:
            return None
        except Exception:
            return None
        head = str(raw).split(".", 1)[0].strip()
        try:
            return int(head)
        except ValueError:
            return None

    def _interactions_sdk_supports_current_schema(self) -> bool:
        major = self._installed_google_genai_major()
        if major is None:
            # Unknown install: keep the configured default rather than guessing.
            return True
        return major >= self._INTERACTIONS_SDK_MIN_MAJOR

    def _default_google_transport(self) -> str:
        """Default transport, downgraded when the installed SDK cannot speak Interactions."""
        if self._is_google_agent_interaction_model():
            # Agent interactions (deep-research/antigravity) exist only on the
            # Interactions transport; generate_content cannot serve them.
            return "interactions"
        if self._interactions_sdk_supports_current_schema():
            return "interactions"
        logger.warning(
            "[Gemini] Installed google-genai major=%s cannot speak the current Interactions schema; "
            "using generate_content until dependencies are reinstalled.",
            self._installed_google_genai_major(),
        )
        return "generate_content"

    def _is_google_agent_interaction_model(self) -> bool:
        model_lower = str(getattr(self, "model", "") or "").lower()
        return any(marker in model_lower for marker in self._INTERACTIONS_AGENT_MARKERS)

    def _should_use_interactions_api(self) -> bool:
        mode = self._resolve_google_transport()
        if mode == "generate_content":
            return False
        if mode == "auto":
            return self._is_google_agent_interaction_model()
        return True

    def _get_previous_interaction_id(self, messages: list[Message]) -> str | None:
        """히스토리에서 마지막 assistant 메시지의 interaction_id 추출"""
        for msg in reversed(messages):
            if msg.role == "assistant" and msg.metadata:
                interaction_id = msg.metadata.get("interaction_id")
                if interaction_id:
                    return interaction_id
        return None

    @staticmethod
    def _extract_message_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            )
        return ""

    @staticmethod
    def _guess_interaction_mime_type(part: dict[str, Any]) -> str | None:
        candidates = [
            part.get("mime_type"),
            part.get("mime"),
            part.get("content_type"),
        ]
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

        filename = part.get("filename") or part.get("file_name") or part.get("name")
        if isinstance(filename, str) and filename.strip():
            guessed, _ = mimetypes.guess_type(filename.strip())
            if guessed:
                return guessed
        return None

    @staticmethod
    def _resolve_interaction_media_type(*, part_type: str | None, mime_type: str | None) -> str | None:
        normalized_type = str(part_type or "").strip().lower()
        normalized_mime = str(mime_type or "").strip().lower()

        if normalized_type == "image_url" or normalized_mime.startswith("image/"):
            return "image"
        if normalized_type in {"audio", "audio_url"} or normalized_mime.startswith("audio/"):
            return "audio"
        if normalized_type in {"video", "video_url"} or normalized_mime.startswith("video/"):
            return "video"
        if normalized_type in {"file", "document"} or normalized_mime:
            return "document"
        return None

    @staticmethod
    def _build_interaction_media_uri(raw_value: Any, *, mime_type: str | None = None) -> str | None:
        if isinstance(raw_value, str) and raw_value.strip():
            normalized = raw_value.strip()
            parsed_mime, parsed_payload = parse_base64_data_url(normalized)
            if isinstance(parsed_payload, str) and parsed_payload.strip():
                resolved_mime = parsed_mime or mime_type or "application/octet-stream"
                return f"data:{resolved_mime};base64,{parsed_payload.strip()}"
            return normalized
        return None

    @staticmethod
    def _resolve_interaction_file_raw_value(part: dict[str, Any]) -> Any:
        direct_value = part.get("file_uri") or part.get("uri")
        if isinstance(direct_value, str) and direct_value.strip():
            return direct_value

        for candidate in (part.get("file_url"), part.get("reference"), part.get("url")):
            if isinstance(candidate, str) and candidate.strip():
                normalized = candidate.strip()
                if normalized.startswith(("https://", "http://")):
                    return normalized

        return (
            part.get("file_data")
            or part.get("content_base64")
            or part.get("data")
            or part.get("content")
        )

    def _extract_interaction_input_items(self, content: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for part in to_content_parts(content):
            if not isinstance(part, dict):
                continue

            part_type = str(part.get("type") or "").strip().lower()
            if part_type == "text":
                text = part.get("text")
                if isinstance(text, str) and text:
                    items.append({"type": "text", "text": text})
                continue

            if part_type == "image_url":
                url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else None
                uri = self._build_interaction_media_uri(url, mime_type="image/*")
                if uri:
                    items.append({"type": "image", "uri": uri})
                continue

            if part_type in {"audio", "audio_url", "video", "video_url"}:
                media_url = (
                    part.get("audio_url")
                    or part.get("video_url")
                    or part.get("url")
                )
                media_type = self._resolve_interaction_media_type(
                    part_type=part_type,
                    mime_type=self._guess_interaction_mime_type(part),
                )
                uri = self._build_interaction_media_uri(media_url, mime_type=self._guess_interaction_mime_type(part))
                if media_type and uri:
                    items.append({"type": media_type, "uri": uri})
                continue

            if part_type in {"inline_data", "file", "document"}:
                mime_type = self._guess_interaction_mime_type(part)
                media_type = self._resolve_interaction_media_type(part_type=part_type, mime_type=mime_type)
                raw_value = self._resolve_interaction_file_raw_value(part)
                uri = self._build_interaction_media_uri(raw_value, mime_type=mime_type)
                if media_type and uri:
                    items.append({"type": media_type, "uri": uri})
                continue

        return items

    @staticmethod
    def _collapse_interaction_input(items: list[dict[str, Any]]) -> str | list[dict[str, Any]]:
        filtered = [item for item in items if isinstance(item, dict) and item.get("type")]
        if not filtered:
            return ""
        if len(filtered) == 1 and filtered[0].get("type") == "text":
            text = filtered[0].get("text")
            return text if isinstance(text, str) else ""
        return filtered

    @staticmethod
    def _parse_file_search_tools(file_stores: Any) -> list[dict[str, Any]] | None:
        store_names: list[str] = []
        if isinstance(file_stores, str):
            store_names = [s.strip() for s in file_stores.split(",") if s.strip()]
        elif isinstance(file_stores, list):
            store_names = [str(s).strip() for s in file_stores if str(s).strip()]

        if not store_names:
            return None
        return [{"type": "file_search", "file_search_store_names": store_names}]

    def _normalize_interaction_thinking_summaries(self, raw_value: Any) -> str:
        value = str(raw_value or "auto").strip().lower()
        if value not in self._INTERACTION_THINKING_SUMMARIES_VALUES:
            logger.warning(
                "[Gemini Interactions] Invalid thinking_summaries=%r. Falling back to 'auto'.",
                raw_value,
            )
            return "auto"
        return value

    @staticmethod
    def _extract_interaction_usage(usage: Any) -> dict[str, int] | None:
        if usage is None:
            return None

        def _first_int(*names: str) -> int:
            for name in names:
                value = getattr(usage, name, None)
                if isinstance(value, int):
                    return value
            return 0

        input_tokens = _first_int("input_tokens", "prompt_token_count", "prompt_tokens", "total_input_tokens")
        output_tokens = _first_int(
            "output_tokens",
            "candidates_token_count",
            "completion_tokens",
            "total_output_tokens",
        )
        total_tokens = _first_int("total_tokens", "total_token_count")
        thoughts_tokens = _first_int("thoughts_token_count", "thoughts_tokens")
        if total_tokens <= 0:
            total_tokens = input_tokens + output_tokens

        if input_tokens <= 0 and output_tokens <= 0 and total_tokens <= 0 and thoughts_tokens <= 0:
            return None

        payload = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
        }
        if thoughts_tokens > 0:
            payload["thoughts_tokens"] = thoughts_tokens
        return payload

    @staticmethod
    def _map_interaction_delta_to_event(delta: Any) -> dict[str, Any] | None:
        delta_type = getattr(delta, "type", None)
        if delta_type == "text":
            text = getattr(delta, "text", None)
            if isinstance(text, str) and text:
                return {"type": "content", "content": text}
            return None

        if delta_type in {"thought", "thinking"}:
            thought = getattr(delta, "thought", None)
            if isinstance(thought, str) and thought:
                return {"type": "thinking", "provider": "google", "content": thought}
            text = getattr(delta, "text", None)
            if isinstance(text, str) and text:
                return {"type": "thinking", "provider": "google", "content": text}
            return None

        if delta_type == "thought_summary":
            content = ""
            nested = getattr(delta, "content", None)
            if nested is not None and hasattr(nested, "text"):
                nested_text = getattr(nested, "text", None)
                if isinstance(nested_text, str):
                    content = nested_text
            if not content:
                text = getattr(delta, "text", None)
                if isinstance(text, str):
                    content = text
            if content:
                # google-genai's own DeltaThoughtSummary contract: each delta is "a new summary
                # item to be added to the thought" -- a discrete paragraph, not an incremental
                # continuation of the previous one. Tag it so the streaming merge layer never
                # character-diffs two independent summary items against each other (that produces
                # glued/garbled duplicate text when consecutive summaries restate similar wording).
                return {
                    "type": "thinking",
                    "provider": "google",
                    "content": content,
                    "new_thinking_item": True,
                }
            return None

        if delta_type == "thought_signature":
            signature = getattr(delta, "signature", None)
            if isinstance(signature, str) and signature:
                return {"type": "thinking_signature", "provider": "google", "signature": signature}
            return None

        return None

    @staticmethod
    def _extract_interaction_error_message(error: Any) -> str:
        if isinstance(error, dict):
            for key in ("message", "error", "details"):
                value = error.get(key)
                if value not in (None, ""):
                    return str(value)

        for attr in ("message", "error", "details"):
            value = getattr(error, attr, None)
            if value not in (None, ""):
                return str(value)

        text = str(error).strip()
        if text:
            return text
        return "Google interaction failed without provider error payload"

    def _resolve_interaction_call_options(self, messages: list[Message]) -> dict[str, Any]:
        interaction_cfg = self._google_transport_config()
        prev_id = self._get_previous_interaction_id(messages)
        is_agent = self._is_google_agent_interaction_model()

        background = bool(interaction_cfg.get("background", False))
        store = bool(interaction_cfg.get("store", True))
        if is_agent:
            if interaction_cfg.get("background") is False:
                logger.warning("[Gemini Interactions] Agent interactions require background=true; overriding requested false.")
            if interaction_cfg.get("store") is False:
                logger.warning("[Gemini Interactions] Agent background execution requires store=true; overriding requested false.")
            background = True
            store = True
        elif background and not store:
            logger.warning("[Gemini Interactions] background=true requires store=true; overriding requested false.")
            store = True

        thinking_summaries = self._normalize_interaction_thinking_summaries(
            interaction_cfg.get("thinking_summaries", "auto")
        )
        tools = self._parse_file_search_tools(
            interaction_cfg.get("file_search_stores") or interaction_cfg.get("file_search_store_names")
        )

        return {
            "prev_id": prev_id,
            "background": background,
            "store": store,
            "thinking_summaries": thinking_summaries,
            "tools": tools,
            "is_agent": is_agent,
        }

    @staticmethod
    def _interaction_steps_text(interaction: Any) -> str:
        """Collect assistant text from the google-genai 3.x ``steps`` surface.

        3.x removed ``Interaction.outputs``; final text now arrives as ``model_output``
        steps whose ``content`` list holds text content items.
        """
        steps = getattr(interaction, "steps", None)
        if not isinstance(steps, list):
            return ""
        parts: list[str] = []
        for step in steps:
            if getattr(step, "type", None) != "model_output":
                continue
            contents = getattr(step, "content", None)
            if not isinstance(contents, list):
                continue
            for item in contents:
                if getattr(item, "type", None) != "text":
                    continue
                text = getattr(item, "text", None)
                if isinstance(text, str) and text:
                    parts.append(text)
        return "".join(parts)

    @staticmethod
    def _interaction_output_text(interaction: Any) -> str:
        outputs = getattr(interaction, "outputs", None) or getattr(interaction, "output", None)
        if not outputs:
            return GoogleProviderInteractionMixin._interaction_steps_text(interaction)
        last_output = outputs[-1] if isinstance(outputs, list) else outputs
        text = getattr(last_output, "text", None)
        if isinstance(text, str):
            return text
        content = getattr(last_output, "content", None)
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
                else:
                    part_text = getattr(part, "text", None)
                    if isinstance(part_text, str):
                        parts.append(part_text)
            return "".join(parts)
        return ""

    def _build_interaction_metadata(self, interaction: Any, interaction_id: str | None) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "google_transport": "interactions",
        }
        if interaction_id:
            metadata["interaction_id"] = interaction_id
        usage_payload = self._extract_interaction_usage(getattr(interaction, "usage", None))
        if usage_payload is not None:
            metadata["usage"] = usage_payload
        if hasattr(interaction, "grounding_metadata") and interaction.grounding_metadata:
            metadata["grounding_metadata"] = interaction.grounding_metadata
        return metadata

    def _build_interactions_generation_config(self, final_config: Any) -> dict[str, Any] | None:
        # Interactions uses its own GenerationConfigParam shape; this method intentionally
        # copies only fields supported by that surface.
        sampling_parameters_deprecated = GoogleProviderConfigToolsMixin._uses_sampling_parameter_deprecation(
            getattr(self, "model", None)
        )
        generation_config: dict[str, Any] = {}
        for name in (
            "max_output_tokens",
            "seed",
            "stop_sequences",
            "response_modalities",
            "speech_config",
            "image_config",
        ):
            value = getattr(final_config, name, None)
            if value is not None:
                generation_config[name] = value

        if not sampling_parameters_deprecated:
            for name in ("temperature", "top_p"):
                value = getattr(final_config, name, None)
                if value is not None:
                    generation_config[name] = value

        thinking_config = getattr(final_config, "thinking_config", None)
        thinking_level = getattr(thinking_config, "thinking_level", None) if thinking_config is not None else None
        if thinking_level is not None:
            generation_config["thinking_level"] = str(getattr(thinking_level, "value", thinking_level)).lower()

        interaction_cfg = self._google_transport_config()
        if "thinking_summaries" in interaction_cfg:
            generation_config["thinking_summaries"] = self._normalize_interaction_thinking_summaries(
                interaction_cfg.get("thinking_summaries")
            )
        return generation_config or None

    @staticmethod
    def _is_gemini3_interactions_tool_combination_model(model_name: str | None) -> bool:
        """Interactions API built-in + function tool combination gate.

        Gemini 4 계열도 generateContent와 같은 tool context 순환을 지원하므로
        Gemini 3와 동일하게 취급한다.
        """
        normalized = str(model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-4", "gemini4", "gemini-3", "gemini3"))

    @staticmethod
    def _jsonable_interactions_payload(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, list):
            return [GoogleProviderInteractionMixin._jsonable_interactions_payload(item) for item in value]
        if isinstance(value, tuple):
            return [GoogleProviderInteractionMixin._jsonable_interactions_payload(item) for item in value]
        if isinstance(value, dict):
            return {
                str(key): GoogleProviderInteractionMixin._jsonable_interactions_payload(item)
                for key, item in value.items()
                if item is not None
            }
        if hasattr(value, "model_dump"):
            return value.model_dump(by_alias=True, exclude_none=True)
        fields = getattr(value, "model_fields_set", None)
        if isinstance(fields, set):
            return {
                field: GoogleProviderInteractionMixin._jsonable_interactions_payload(getattr(value, field, None))
                for field in fields
                if getattr(value, field, None) is not None
            }
        if hasattr(value, "__dict__"):
            return {
                str(key): GoogleProviderInteractionMixin._jsonable_interactions_payload(item)
                for key, item in vars(value).items()
                if not key.startswith("_") and item is not None
            }
        return value

    @staticmethod
    def _convert_interactions_native_tool(tool: Any) -> dict[str, Any] | None:
        if getattr(tool, "google_search", None) is not None:
            return {"type": "google_search"}
        if getattr(tool, "code_execution", None) is not None:
            return {"type": "code_execution"}
        if getattr(tool, "url_context", None) is not None:
            return {"type": "url_context"}
        google_maps = getattr(tool, "google_maps", None)
        if google_maps is not None:
            payload: dict[str, Any] = {"type": "google_maps"}
            if getattr(google_maps, "enable_widget", None) is True:
                payload["enable_widget"] = True
            return payload
        file_search = getattr(tool, "file_search", None)
        if file_search is not None:
            store_names = getattr(file_search, "file_search_store_names", None)
            payload = {"type": "file_search"}
            if store_names:
                payload["file_search_store_names"] = list(store_names)
            metadata_filter = getattr(file_search, "metadata_filter", None)
            if metadata_filter:
                payload["metadata_filter"] = metadata_filter
            return payload
        declarations = getattr(tool, "function_declarations", None)
        if declarations:
            converted: list[dict[str, Any]] = []
            for declaration in declarations:
                name = getattr(declaration, "name", None)
                if not name:
                    continue
                payload = {
                    "type": "function",
                    "name": name,
                    "description": getattr(declaration, "description", "") or "",
                }
                parameters = getattr(declaration, "parameters", None)
                if parameters is not None:
                    payload["parameters"] = GoogleProviderInteractionMixin._jsonable_interactions_payload(parameters)
                converted.append(payload)
            if converted:
                return converted[0] if len(converted) == 1 else {"type": "function_group", "functions": converted}
        return None

    def _build_interactions_tools_from_config(self, final_config: Any) -> list[dict[str, Any]] | None:
        converted_tools: list[dict[str, Any]] = []
        for tool in getattr(final_config, "tools", None) or []:
            converted = self._convert_interactions_native_tool(tool)
            if converted is None:
                continue
            if converted.get("type") == "function_group":
                converted_tools.extend(converted.get("functions") or [])
            else:
                converted_tools.append(converted)
        return converted_tools or None

    def _build_interactions_builtin_tools(self) -> list[dict[str, Any]]:
        native_tool_requests = self._extract_native_tool_requests()
        builtin_tools: list[dict[str, Any]] = []

        if native_tool_requests.get("google_search"):
            builtin_tools.append({"type": "google_search"})
        if native_tool_requests.get("code_execution"):
            builtin_tools.append({"type": "code_execution"})
        if native_tool_requests.get("url_context"):
            builtin_tools.append({"type": "url_context"})
        if native_tool_requests.get("google_maps") and self._supports_google_maps():
            google_maps_tool: dict[str, Any] = {"type": "google_maps"}
            if native_tool_requests.get("google_maps_enable_widget"):
                google_maps_tool["enable_widget"] = True
            builtin_tools.append(google_maps_tool)
        if native_tool_requests.get("file_search") and self._supports_file_search():
            store_names = list(dict.fromkeys(native_tool_requests.get("file_search_store_names") or []))
            if store_names:
                file_search_tool: dict[str, Any] = {
                    "type": "file_search",
                    "file_search_store_names": store_names,
                }
                metadata_filter = native_tool_requests.get("file_search_metadata_filter")
                if metadata_filter:
                    file_search_tool["metadata_filter"] = metadata_filter
                builtin_tools.append(file_search_tool)

        return builtin_tools

    def _build_interactions_function_tools(self) -> list[dict[str, Any]]:
        configured_tools = (self.config.get("tools") or []) if isinstance(getattr(self, "config", None), dict) else []
        function_tools: list[dict[str, Any]] = []
        for tool in configured_tools:
            if isinstance(tool, dict) and tool.get("type") in (
                "grounding",
                "google_search",
                "code_execution",
                "url_context",
                "url-context",
                "google_maps",
                "maps_grounding",
                "file_search",
            ):
                continue
            declaration = self._convert_utcp_to_native(tool)
            if declaration is None:
                continue
            converted = self._convert_interactions_native_tool(
                type("_InteractionsFunctionTool", (), {"function_declarations": [declaration]})()
            )
            if not converted:
                continue
            if converted.get("type") == "function_group":
                function_tools.extend(converted.get("functions") or [])
            else:
                function_tools.append(converted)
        return function_tools

    def _build_interactions_tools_payload(self) -> list[dict[str, Any]] | None:
        builtin_tools = self._build_interactions_builtin_tools()
        function_tools = self._build_interactions_function_tools()
        if builtin_tools and function_tools and not self._is_gemini3_interactions_tool_combination_model(self.model):
            logger.warning(
                "[Gemini Interactions] Built-in + custom tool combination is Gemini 3 only; "
                "preserving legacy native-tool priority for model=%s.",
                self.model,
            )
            return builtin_tools
        combined = builtin_tools + function_tools
        return combined or None

    @staticmethod
    def _interactions_tool_payload_has_mixed_context(tools: list[dict[str, Any]] | None) -> bool:
        if not tools:
            return False
        has_builtin = any(isinstance(tool, dict) and tool.get("type") != "function" for tool in tools)
        has_function = any(isinstance(tool, dict) and tool.get("type") == "function" for tool in tools)
        return has_builtin and has_function

    def _build_model_interaction_kwargs(self, messages: list[Message], *, stream: bool = False) -> dict[str, Any]:
        prompt = self._build_input_for_interaction(messages)
        options = self._resolve_interaction_call_options(messages)
        prompt_contents, system_instruction = self._build_prompt(messages)
        final_config = self._build_generate_config(cached_content_name=None)
        self._validate_non_empty_prompt(prompt_contents)
        generation_config = self._build_interactions_generation_config(final_config)
        tools = self._build_interactions_tools_payload()
        if tools is None:
            tools = self._build_interactions_tools_from_config(final_config)
        if tools is None:
            tools = options["tools"]
        if self._interactions_tool_payload_has_mixed_context(tools):
            generation_config = dict(generation_config or {})
            generation_config.setdefault("tool_choice", "validated")

        kwargs = {
            "model": self.model,
            "input": prompt,
            "background": options["background"],
            "store": options["store"],
            "previous_interaction_id": options["prev_id"],
            "generation_config": generation_config,
            "system_instruction": system_instruction,
            "tools": tools,
        }
        if stream:
            kwargs["stream"] = True
        return {key: value for key, value in kwargs.items() if value is not None}

    def _build_agent_interaction_kwargs(self, messages: list[Message], *, stream: bool = False) -> dict[str, Any]:
        prompt = self._build_input_for_interaction(messages)
        options = self._resolve_interaction_call_options(messages)
        kwargs = {
            "agent": self.model,
            "input": prompt,
            "background": options["background"],
            "store": options["store"],
            "previous_interaction_id": options["prev_id"],
            "tools": options["tools"],
            "agent_config": {"type": "deep-research", "thinking_summaries": options["thinking_summaries"]},
        }
        if stream:
            kwargs["stream"] = True
        return {key: value for key, value in kwargs.items() if value is not None}

    def _build_input_for_interaction(self, messages: list[Message]) -> Any:
        """Interactions API용 입력 빌드."""
        prev_id = self._get_previous_interaction_id(messages)
        last_user_msg = next((msg for msg in reversed(messages) if msg.role == "user"), None)
        last_user_input = self._extract_interaction_input_items(last_user_msg.content) if last_user_msg else []
        if prev_id:
            return self._collapse_interaction_input(last_user_input)

        latest_user_has_media = any(item.get("type") != "text" for item in last_user_input)

        prompt_parts = []
        for msg in messages:
            if latest_user_has_media and last_user_msg is not None and msg is last_user_msg:
                continue
            role_label = "System" if msg.role == "system" else ("User" if msg.role == "user" else "Assistant")
            text = self._extract_message_text(msg.content)
            if text:
                prompt_parts.append(f"{role_label}: {text}")

        if latest_user_has_media:
            interaction_input: list[dict[str, Any]] = []
            context_text = "\n\n".join(prompt_parts).strip()
            if context_text:
                interaction_input.append({"type": "text", "text": context_text})
            interaction_input.extend(last_user_input)
            return self._collapse_interaction_input(interaction_input)

        history_text = "\n\n".join(prompt_parts).strip()
        if history_text:
            return history_text
        return self._collapse_interaction_input(last_user_input)

    async def _ainvoke_interaction(self, messages: list[Message]) -> Message:
        """Call Interactions API for model or agent interactions."""
        is_agent = self._is_google_agent_interaction_model()
        create_kwargs = (
            self._build_agent_interaction_kwargs(messages)
            if is_agent
            else self._build_model_interaction_kwargs(messages)
        )
        logger.info(
            "[Gemini Interactions] Starting %s interaction (prev_id=%s)",
            "agent" if is_agent else "model",
            create_kwargs.get("previous_interaction_id"),
        )

        interaction = await asyncio.to_thread(self.client.interactions.create, **create_kwargs)
        interaction_id = getattr(interaction, "id", None)
        status = getattr(interaction, "status", None)

        if not create_kwargs.get("background") and status in (None, "completed"):
            text = self._interaction_output_text(interaction)
            return Message.assistant(text, metadata=self._build_interaction_metadata(interaction, interaction_id))

        if not interaction_id:
            text = self._interaction_output_text(interaction)
            return Message.assistant(text, metadata=self._build_interaction_metadata(interaction, None))

        logger.info("[Gemini Interactions] Interaction started: %s", interaction_id)

        max_wait = int((self._google_transport_config().get("max_wait_seconds") or 1800))
        poll_interval = float((self._google_transport_config().get("poll_interval_seconds") or 10))
        start_time = time.time()

        while time.time() - start_time < max_wait:
            interaction = await asyncio.to_thread(self.client.interactions.get, interaction_id)
            status = getattr(interaction, "status", None)
            if status == "completed":
                text = self._interaction_output_text(interaction)
                return Message.assistant(text, metadata=self._build_interaction_metadata(interaction, interaction_id))

            if status == "failed":
                error_payload = getattr(interaction, "error", None)
                error_msg = self._extract_interaction_error_message(error_payload)
                logger.error("[Gemini Interactions] Interaction failed: %s", error_msg)
                raise GoogleInteractionError(error_msg, interaction=interaction, error=error_payload)

            logger.debug("[Gemini Interactions] In progress... %s (status: %s)", interaction_id, status)
            await asyncio.sleep(poll_interval)

        raise TimeoutError(f"Google Interactions task timed out after {max_wait} seconds")

    async def _astream_interaction(self, messages: list[Message]) -> AsyncGenerator:
        """Stream interactions with the SDK async transport and owned response lifetime."""
        is_agent = self._is_google_agent_interaction_model()
        logger.info(
            "[Gemini Interactions] Starting streaming %s interaction",
            "agent" if is_agent else "model",
        )

        stream_kwargs = (
            self._build_agent_interaction_kwargs(messages, stream=True)
            if is_agent
            else self._build_model_interaction_kwargs(messages, stream=True)
        )
        stream = await self.client.aio.interactions.create(**stream_kwargs)
        interaction_id = None
        has_yielded_content = False
        primary_error: BaseException | None = None
        try:
            async for chunk in stream:
                # DEBUG: Log raw chunk for investigation
                logger.debug(f"[Gemini Deep Research] Stream event: {chunk.event_type}")
                event_id = getattr(chunk, "event_id", None)

                # Events based on SDK documentation
                if chunk.event_type in {"interaction.start", "interaction.created"}:
                    interaction_id = chunk.interaction.id
                    logger.info(f"[Gemini Deep Research] Stream started: {interaction_id}")
                    metadata = {"type": "response_metadata", "interaction_id": interaction_id}
                    if isinstance(event_id, str) and event_id:
                        metadata["event_id"] = event_id
                    yield metadata

                elif chunk.event_type in {"content.delta", "step.delta"}:
                    delta = chunk.delta
                    logger.debug(f"[Gemini Deep Research] Content delta: type={delta.type}")
                    mapped_event = self._map_interaction_delta_to_event(delta)
                    if mapped_event is None:
                        logger.warning(f"[Gemini Deep Research] Unknown delta type: {delta.type}")
                    else:
                        if isinstance(event_id, str) and event_id:
                            mapped_event["event_id"] = event_id
                        if interaction_id:
                            mapped_event["interaction_id"] = interaction_id
                        if mapped_event.get("type") == "content":
                            has_yielded_content = True
                        yield mapped_event

                elif chunk.event_type in {"interaction.complete", "interaction.completed"}:
                    # Final interaction object with ID and result
                    interaction = chunk.interaction
                    interaction_id = interaction.id
                    logger.info(f"[Gemini Deep Research] Stream completed: {interaction_id}")

                    # Check for final outputs in the completion chunk (if not already streamed)
                    final_text = self._interaction_output_text(interaction)
                    if not has_yielded_content and final_text:
                        logger.debug(
                            f"[Gemini Interactions] Found final output in completion chunk: {len(final_text)} chars"
                        )
                        # Note: If text was already yielded via content.delta, yielding it again might duplicate.
                        # However, some Interactions streams return only final output at completion.
                        yield {"type": "content", "content": final_text}

                    # Capture usage
                    metadata = {"type": "response_metadata", "interaction_id": interaction_id}
                    if isinstance(event_id, str) and event_id:
                        metadata["event_id"] = event_id
                    usage_payload = self._extract_interaction_usage(getattr(interaction, "usage", None))
                    if usage_payload is not None:
                        metadata["usage"] = usage_payload

                    # Grounding metadata (citations)
                    if hasattr(interaction, "grounding_metadata") and interaction.grounding_metadata:
                        metadata["grounding_metadata"] = interaction.grounding_metadata

                    yield metadata

                elif chunk.event_type == "error":
                    raw_error = getattr(chunk, "error", None)
                    error_payload = {
                        "type": "stream_error",
                        "error": self._extract_interaction_error_message(raw_error),
                        "provider_raw_error": normalize_raw_error_snapshot(raw_error or chunk),
                        "provider_raw_event": to_json_compatible(chunk),
                    }
                    if isinstance(event_id, str) and event_id:
                        error_payload["event_id"] = event_id
                    if interaction_id:
                        error_payload["interaction_id"] = interaction_id
                    yield error_payload

                else:
                    logger.debug(f"[Gemini Deep Research] Unhandled event type: {chunk.event_type}")
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            # Cleanup must not replace a primary failure, cancellation, or GeneratorExit.
            try:
                await stream.close()
            except BaseException:
                if primary_error is None:
                    raise
