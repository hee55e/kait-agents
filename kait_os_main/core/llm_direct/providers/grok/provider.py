"""
xAI Grok provider.

Subtractive refactor:
- keep xAI-specific contract handling here
- reuse the shared OpenAI-compatible Responses stack everywhere else
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.env_flags import coerce_optional_bool_flag
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    normalize_request_conditions,
)
from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible

from ...base import BaseLLMProvider, SemanticStablePrefixHint
from ...message import Message
from ...utils import APIKeyManager, ClientPool, make_pool_key, shared_verify_context
from ..common import bind_tools_into_config, strip_json_schema_defaults
from ..openai.modules import (
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    OpenAIProviderInvocationMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
)
from .reasoning import GrokProviderReasoningMixin

logger = logging.getLogger(__name__)

_client_pool: ClientPool[AsyncOpenAI] = ClientPool("grok")

XAI_BASE_URL = "https://api.x.ai/v1"
XAI_DEFAULT_TIMEOUT_SECONDS = 3600.0
XAI_ENCRYPTED_REASONING_INCLUDE = "reasoning.encrypted_content"
GROK_47_REASONING_MODELS = {"grok-4.7"}
GROK_46_REASONING_MODELS = {"grok-4.6"}
GROK_45_REASONING_MODELS = {"grok-4.5", "grok-4.5-latest"}
GROK_43_REASONING_MODELS = {"grok-4.3", "grok-4.3-latest", "grok-latest"}
GROK_420_AUTO_REASONING_MODELS = {
    "grok-4.20",
    "grok-4.20-reasoning",
    "grok-4.20-reasoning-latest",
    "grok-4.20-0309-reasoning",
}
GROK_420_MULTI_AGENT_MODELS = {
    "grok-4.20-multi-agent",
    "grok-4.20-multi-agent-0309",
}
GROK_REASONING_EFFORT_MODELS = (
    GROK_47_REASONING_MODELS
    | GROK_46_REASONING_MODELS
    | GROK_45_REASONING_MODELS
    | GROK_43_REASONING_MODELS
    | GROK_420_MULTI_AGENT_MODELS
)
GROK_IMAGE_2_MODEL = "grok-imagine-image-2.0"
GROK_IMAGE_MODELS = {GROK_IMAGE_2_MODEL, "grok-imagine-image", "grok-imagine-image-quality"}
DEFAULT_REASONING_EFFORT = "low"
GROK_43_REASONING_EFFORTS = {"none", "low", "medium", "high"}
# grok-4.7/4.6/4.5: none 미지원, 공식 기본값은 high. 4.7과 4.6이 xhigh를 실제 지원한다.
GROK_46_REASONING_EFFORTS = {"low", "medium", "high", "xhigh"}
GROK_47_REASONING_EFFORTS = GROK_46_REASONING_EFFORTS
GROK_45_REASONING_EFFORTS = {"low", "medium", "high"}
GROK_46_DEFAULT_REASONING_EFFORT = "high"
GROK_47_DEFAULT_REASONING_EFFORT = GROK_46_DEFAULT_REASONING_EFFORT
GROK_45_DEFAULT_REASONING_EFFORT = "high"
GROK_MULTI_AGENT_REASONING_EFFORTS = {"low", "medium", "high", "xhigh"}
GROK_NATIVE_TOOLS = {"web_search", "x_search", "code_execution", "collections_search", "file_search", "mcp"}
XAI_WEB_SEARCH_MAX_DOMAIN_FILTERS = 5
XAI_X_SEARCH_MAX_HANDLE_FILTERS = 10
XAI_CODE_EXECUTION_WIRE_TYPE = "code_interpreter"
XAI_RESPONSES_INCLUDE_ALIAS_MAP = {
    "web_search_call_output": "web_search_call.action.sources",
    "code_execution_call_output": "code_interpreter_call.outputs",
    "collections_search_call_output": "file_search_call.results",
    "mcp_call_output": None,
}
XAI_IMAGE_GENERATION_ENDPOINT = "/images/generations"
XAI_IMAGE_EDIT_ENDPOINT = "/images/edits"
XAI_IMAGE_RESPONSE_FORMATS = {"url", "b64_json"}
XAI_IMAGE_RESOLUTIONS = {"1k", "2k"}

XAI_IMAGE_QUALITIES = {"low", "medium", "auto"}
XAI_IMAGE_ASPECT_RATIOS = {
    "1:1",
    "16:9",
    "9:16",
    "4:3",
    "3:4",
    "3:2",
    "2:3",
    "2:1",
    "1:2",
    "19.5:9",
    "9:19.5",
    "20:9",
    "9:20",
    "auto",
}
XAI_IMAGE_MAX_EDIT_IMAGES = 3
XAI_IMAGE_2_ASPECT_RATIOS = XAI_IMAGE_ASPECT_RATIOS | {"21:9", "5:2"}
XAI_IMAGE_2_MAX_EDIT_IMAGES = 5
XAI_IMAGE_MAX_BATCH_SIZE = 10
GROK_STRUCTURED_OUTPUT_TOOL_MODELS = {
    "grok-4.7",
    "grok-4.6",
    "grok-4.5",
    "grok-4.5-latest",
    "grok-4.3",
    "grok-4.3-latest",
    "grok-latest",
    "grok-build-0.1",
    "grok-code-fast",
    "grok-4.20",
    "grok-4.20-reasoning",
    "grok-4.20-reasoning-latest",
    "grok-4.20-0309-reasoning",
    "grok-4.20-non-reasoning",
    "grok-4.20-non-reasoning-latest",
    "grok-4.20-0309-non-reasoning",
    "grok-4.20-multi-agent",
    "grok-4.20-multi-agent-0309",
}
XAI_STRUCTURED_OUTPUT_UNSUPPORTED_SCHEMA_KEYS = {
    "allOf",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "maxItem",
    "minContains",
    "maxContains",
}


class GrokProvider(
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    GrokProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
    OpenAIProviderInvocationMixin,
    BaseLLMProvider,
):
    """xAI Responses API provider over the OpenAI-compatible transport."""

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)

        resolved_api_key = self.bearer_token or APIKeyManager.get_api_key_sync("xai", api_key)
        if not resolved_api_key:
            raise ValueError("xAI API key is required (XAI_API_KEY)")

        base_url = self._extract_base_url() or XAI_BASE_URL
        timeout_seconds = self._resolve_timeout_seconds()
        timeout = httpx.Timeout(timeout_seconds)

        pool_key = make_pool_key(resolved_api_key, base_url, timeout.connect, timeout.read, timeout.write, timeout.pool)

        def create_client():
            logger.info("[Grok] Using Responses API endpoint: %s", base_url)
            # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
            return AsyncOpenAI(
                api_key=resolved_api_key,
                base_url=base_url,
                timeout=timeout,
                http_client=DefaultAsyncHttpxClient(verify=shared_verify_context()),
            )

        self.client = _client_pool.get_or_create(pool_key, create_client)
        self._resolved_api_key = resolved_api_key
        self._base_url = str(base_url).rstrip("/")
        self._timeout = timeout
        self._timeout_seconds = timeout_seconds
        self._image_cache: dict[str, Any] = {}
        self.formatter = self._init_formatter("openai", provider_config=self.config, base_url=base_url)

    def _supports_semantic_stable_prefix_hint(self) -> bool:
        if not self.supports_capability("text") or not self._resolved_api_key:
            return False

        config_scope = self._config_scope(self.config)
        auth_mode = str(config_scope.get("auth_mode") or "api_key").strip().lower()
        if auth_mode != "api_key" or self.bearer_token:
            return False
        try:
            return (urlparse(self._base_url).hostname or "").lower() == "api.x.ai"
        except Exception:
            return False

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        if self._semantic_stable_prefix_cache_opted_out():
            self._semantic_stable_prefix_cache_disabled = True
            return

        operator_key = self._resolve_prompt_cache_key()
        generated_key = getattr(self, "_semantic_stable_prefix_generated_key", None)
        if operator_key and operator_key != generated_key:
            return
        if not self._supports_semantic_stable_prefix_hint():
            return

        key = self._derive_semantic_stable_prefix_key("grok", hint)
        if not key:
            return
        self.config["prompt_cache_key"] = key
        self._semantic_stable_prefix_generated_key = key

    async def ainvoke(self, messages: list[Message]) -> Message:
        if self._is_image_generation_model():
            return await self._ainvoke_image_generation(messages)
        return await super().ainvoke(messages)

    async def astream(self, messages: list[Message]) -> AsyncGenerator[dict[str, Any], None]:
        if self._is_image_generation_model():
            async for event in self._astream_image_generation(messages):
                yield event
            return
        async for event in super().astream(messages):
            yield event

    def _resolve_timeout_seconds(self) -> float:
        cfg = self.config if isinstance(self.config, dict) else {}
        nested = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}
        for candidate in (
            nested.get("timeout"),
            cfg.get("timeout"),
            nested.get("request_timeout"),
            cfg.get("request_timeout"),
        ):
            if candidate is None:
                continue
            try:
                timeout = float(candidate)
            except (TypeError, ValueError):
                logger.warning("[Grok] Ignoring non-numeric timeout candidate: %s", candidate)
                continue
            if timeout > 0:
                return timeout
        return XAI_DEFAULT_TIMEOUT_SECONDS

    @staticmethod
    def _config_scope(config: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(config, dict):
            return {}
        nested = config.get("config")
        if isinstance(nested, dict):
            return nested
        return config

    def _is_image_generation_model(self) -> bool:
        normalized_model = self._normalize_model_identifier(self.model)
        return normalized_model in GROK_IMAGE_MODELS or self.supports_capability("image_generation")

    @staticmethod
    def _message_role(message: Any) -> str | None:
        if isinstance(message, dict):
            role = message.get("role")
        else:
            role = getattr(message, "role", None)
        return str(role).strip().lower() if isinstance(role, str) and role.strip() else None

    @staticmethod
    def _message_content(message: Any) -> Any:
        if isinstance(message, dict):
            return message.get("content")
        return getattr(message, "content", None)

    @staticmethod
    def _extract_image_sources_from_content(content: Any) -> list[dict[str, str]]:
        """이미지 소스를 {"url": ...} 또는 {"file_id": ...} entry로 추출한다.

        url/base64가 있으면 기존 동작 그대로 url entry를 우선하고, url이 없고
        xAI Files API id(file_id)만 있는 part는 file_id entry로 전달한다
        (Imagine × Files 입력 통합 — 재업로드/공개 URL 없이 저장 파일 참조).
        """
        if not isinstance(content, list):
            return []

        image_sources: list[dict[str, str]] = []
        for part in content:
            if not isinstance(part, dict):
                continue

            part_type = str(part.get("type") or "").strip().lower()
            image_url: str | None = None
            file_id: str | None = None

            if part_type in {"image_url", "input_image"}:
                image_payload = part.get("image_url")
                if isinstance(image_payload, dict):
                    candidate = image_payload.get("url") or image_payload.get("image_url")
                    if isinstance(candidate, str) and candidate.strip():
                        image_url = candidate.strip()
                elif isinstance(image_payload, str) and image_payload.strip():
                    image_url = image_payload.strip()
                raw_file_id = part.get("file_id")
                if isinstance(raw_file_id, str) and raw_file_id.strip():
                    file_id = raw_file_id.strip()
            elif part_type == "image":
                source = part.get("source")
                if isinstance(source, dict):
                    source_type = str(source.get("type") or "").strip().lower()
                    if source_type == "url":
                        candidate = source.get("url")
                        if isinstance(candidate, str) and candidate.strip():
                            image_url = candidate.strip()
                    elif source_type == "base64":
                        data = source.get("data")
                        media_type = str(source.get("media_type") or "image/png").strip() or "image/png"
                        if isinstance(data, str) and data.strip():
                            image_url = data.strip()
                            if not image_url.startswith("data:"):
                                image_url = f"data:{media_type};base64,{image_url}"
                    raw_file_id = source.get("file_id") or part.get("file_id")
                    if isinstance(raw_file_id, str) and raw_file_id.strip():
                        file_id = raw_file_id.strip()

            if image_url:
                image_sources.append({"url": image_url})
            elif file_id:
                image_sources.append({"file_id": file_id})

        return image_sources

    @staticmethod
    def _guess_image_mime_type(b64_data: str | None) -> str:
        if isinstance(b64_data, str):
            if b64_data.startswith("iVBOR"):
                return "image/png"
            if b64_data.startswith("/9j/"):
                return "image/jpeg"
        return "image/png"

    def _resolve_image_response_format(self, processor_config: dict[str, Any]) -> str:
        for candidate in (
            processor_config.get("response_format"),
            processor_config.get("image_response_format"),
            self.config.get("response_format") if isinstance(self.config, dict) else None,
        ):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip().lower()
            if normalized in XAI_IMAGE_RESPONSE_FORMATS:
                return normalized
            logger.warning("[Grok] Ignoring unsupported image response_format: %s", candidate)
        return "b64_json"

    def _resolve_image_quality(self, processor_config: dict[str, Any]) -> str | None:
        if self._normalize_model_identifier(self.model) != GROK_IMAGE_2_MODEL:
            return None
        for candidate in (
            processor_config.get("quality"),
            processor_config.get("image_quality"),
            self.config.get("quality") if isinstance(self.config, dict) else None,
        ):
            if candidate in (None, ""):
                continue
            if isinstance(candidate, str) and candidate.strip().lower() in XAI_IMAGE_QUALITIES:
                return candidate.strip().lower()
            logger.warning("[Grok] Ignoring unsupported image quality: %s", candidate)
        return "medium"

    def _resolve_image_resolution(self, processor_config: dict[str, Any]) -> str | None:
        for candidate in (
            processor_config.get("resolution"),
            processor_config.get("image_resolution"),
            self.config.get("resolution") if isinstance(self.config, dict) else None,
        ):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip().lower()
            if normalized in XAI_IMAGE_RESOLUTIONS:
                return normalized
            logger.warning("[Grok] Ignoring unsupported image resolution: %s", candidate)
        return None

    def _resolve_image_aspect_ratio(self, processor_config: dict[str, Any]) -> str | None:
        allowed = (
            XAI_IMAGE_2_ASPECT_RATIOS
            if self._normalize_model_identifier(self.model) == GROK_IMAGE_2_MODEL
            else XAI_IMAGE_ASPECT_RATIOS
        )
        for candidate in (
            processor_config.get("aspect_ratio"),
            processor_config.get("image_aspect_ratio"),
            self.config.get("aspect_ratio") if isinstance(self.config, dict) else None,
        ):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip()
            if normalized in allowed:
                return normalized
            logger.warning("[Grok] Ignoring unsupported image aspect_ratio: %s", candidate)
        return None

    def _resolve_image_batch_size(self, processor_config: dict[str, Any]) -> int:
        for candidate in (
            processor_config.get("n"),
            processor_config.get("image_count"),
            self.config.get("n") if isinstance(self.config, dict) else None,
        ):
            if candidate is None:
                continue
            try:
                batch_size = int(candidate)
            except (TypeError, ValueError):
                logger.warning("[Grok] Ignoring non-numeric image batch size: %s", candidate)
                continue
            if batch_size < 1:
                return 1
            if batch_size > XAI_IMAGE_MAX_BATCH_SIZE:
                logger.info(
                    "[Grok] Clamping image batch size from %s to %s",
                    batch_size,
                    XAI_IMAGE_MAX_BATCH_SIZE,
                )
                return XAI_IMAGE_MAX_BATCH_SIZE
            return batch_size
        return 1

    _XAI_STORAGE_EXPIRES_MIN_SECONDS = 3600
    _XAI_STORAGE_EXPIRES_MAX_SECONDS = 2592000

    @classmethod
    def _normalize_storage_expires_after(cls, raw_value: Any, *, field_label: str) -> int | None:
        if isinstance(raw_value, bool) or not isinstance(raw_value, int):
            if raw_value is not None:
                logger.warning("[Grok] Ignoring non-integer %s=%s", field_label, raw_value)
            return None
        if not (cls._XAI_STORAGE_EXPIRES_MIN_SECONDS <= raw_value <= cls._XAI_STORAGE_EXPIRES_MAX_SECONDS):
            logger.warning(
                "[Grok] Ignoring out-of-range %s=%s (expected 3600..2592000 seconds)",
                field_label,
                raw_value,
            )
            return None
        return raw_value

    def _resolve_image_storage_options(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        """Imagine × Files 출력 통합: storage_options.{filename, expires_after, public_url}."""
        raw_options = None
        for candidate in (
            processor_config.get("storage_options"),
            self.config.get("storage_options") if isinstance(self.config, dict) else None,
        ):
            if isinstance(candidate, dict) and candidate:
                raw_options = candidate
                break
        if raw_options is None:
            return None

        filename = raw_options.get("filename")
        if not isinstance(filename, str) or not filename.strip():
            logger.warning("[Grok] Ignoring storage_options without required filename")
            return None

        normalized: dict[str, Any] = {"filename": filename.strip()}

        expires_after = self._normalize_storage_expires_after(
            raw_options.get("expires_after"), field_label="storage_options.expires_after"
        )
        if expires_after is not None:
            normalized["expires_after"] = expires_after

        raw_public_url = raw_options.get("public_url")
        if isinstance(raw_public_url, bool):
            normalized["public_url"] = raw_public_url
        elif isinstance(raw_public_url, dict):
            public_url_payload: dict[str, Any] = {}
            public_expires_after = self._normalize_storage_expires_after(
                raw_public_url.get("expires_after"),
                field_label="storage_options.public_url.expires_after",
            )
            if public_expires_after is not None:
                public_url_payload["expires_after"] = public_expires_after
            normalized["public_url"] = public_url_payload if public_url_payload else True
        elif raw_public_url is not None:
            logger.warning(
                "[Grok] Ignoring unsupported storage_options.public_url=%s (expected bool or object)",
                raw_public_url,
            )

        return normalized

    @staticmethod
    def _normalize_image_file_output(raw_file_output: Any) -> dict[str, Any] | None:
        """Imagine 응답의 file_output(영속 저장 결과)을 그대로 보존한다."""
        if not isinstance(raw_file_output, dict):
            return None
        normalized = {
            key: raw_file_output[key]
            for key in (
                "file_id",
                "filename",
                "expires_at",
                "public_url",
                "public_url_expires_at",
                "public_url_error",
            )
            if raw_file_output.get(key) is not None
        }
        return normalized or None

    def _build_image_request(self, messages: list[Message]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        processor_config = self._config_scope(self.config)
        last_user_prompt = ""
        latest_user_content: Any = None

        for message in messages or []:
            if self._message_role(message) != "user":
                continue
            content = self._message_content(message)
            text = extract_text(content).strip()
            if text:
                last_user_prompt = text
            latest_user_content = content

        prompt = extract_text(latest_user_content).strip() if latest_user_content is not None else ""
        if not prompt:
            prompt = last_user_prompt
        if not prompt:
            raise ValueError("grok-imagine-image requires a non-empty user prompt")

        def _image_entry_key(entry: dict[str, str]) -> str:
            return entry.get("url") or entry.get("file_id") or ""

        max_edit_images = (
            XAI_IMAGE_2_MAX_EDIT_IMAGES
            if self._normalize_model_identifier(self.model) == GROK_IMAGE_2_MODEL
            else XAI_IMAGE_MAX_EDIT_IMAGES
        )
        current_images = self._extract_image_sources_from_content(latest_user_content)
        selected_images: list[dict[str, str]] = []
        seen_images: set[str] = set()

        for image_entry in current_images:
            entry_key = _image_entry_key(image_entry)
            if entry_key and entry_key not in seen_images:
                selected_images.append(image_entry)
                seen_images.add(entry_key)

        used_history_images = False
        if not selected_images:
            for message in reversed(messages or []):
                role = self._message_role(message)
                if role not in {"assistant", "user"}:
                    continue
                for image_entry in self._extract_image_sources_from_content(self._message_content(message)):
                    entry_key = _image_entry_key(image_entry)
                    if not entry_key or entry_key in seen_images:
                        continue
                    selected_images.append(image_entry)
                    seen_images.add(entry_key)
                    used_history_images = True
                    if len(selected_images) >= max_edit_images:
                        break
                if len(selected_images) >= max_edit_images:
                    break

        if len(selected_images) > max_edit_images:
            logger.info(
                "[Grok] Trimming image edit inputs from %s to %s",
                len(selected_images),
                max_edit_images,
            )
            selected_images = selected_images[:max_edit_images]

        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "response_format": self._resolve_image_response_format(processor_config),
        }

        resolution = self._resolve_image_resolution(processor_config)
        if resolution:
            payload["resolution"] = resolution

        aspect_ratio = self._resolve_image_aspect_ratio(processor_config)
        batch_size = self._resolve_image_batch_size(processor_config)

        request_meta = {
            "prompt": prompt,
            "used_history_images": used_history_images,
            "image_input_count": len(selected_images),
            "response_format": payload["response_format"],
        }
        if resolution:
            request_meta["resolution"] = resolution

        def _image_entry_payload(entry: dict[str, str]) -> dict[str, str]:
            # Files API 입력: {"file_id": ...} 그대로. URL 입력: 기존 wire 형태 유지.
            if entry.get("file_id"):
                return {"file_id": entry["file_id"]}
            return {"url": entry.get("url", ""), "type": "image_url"}

        storage_options = self._resolve_image_storage_options(processor_config)
        if storage_options:
            payload["storage_options"] = storage_options
            request_meta["storage_filename"] = storage_options.get("filename")

        file_input_count = sum(1 for entry in selected_images if entry.get("file_id"))
        if file_input_count:
            request_meta["file_input_count"] = file_input_count

        quality = self._resolve_image_quality(processor_config)
        if quality:
            payload["quality"] = quality
            request_meta["quality"] = quality

        if selected_images:
            if len(selected_images) == 1:
                payload["image"] = _image_entry_payload(selected_images[0])
                if aspect_ratio:
                    logger.info("[Grok] Ignoring aspect_ratio for single-image edit request.")
            else:
                payload["images"] = [_image_entry_payload(entry) for entry in selected_images]
                if aspect_ratio:
                    payload["aspect_ratio"] = aspect_ratio
                    request_meta["aspect_ratio"] = aspect_ratio
            return XAI_IMAGE_EDIT_ENDPOINT, payload, request_meta

        if batch_size > 1:
            payload["n"] = batch_size
            request_meta["n"] = batch_size
        if aspect_ratio:
            payload["aspect_ratio"] = aspect_ratio
            request_meta["aspect_ratio"] = aspect_ratio
        return XAI_IMAGE_GENERATION_ENDPOINT, payload, request_meta

    @staticmethod
    def _extract_xai_error_message(error_payload: Any) -> str | None:
        if isinstance(error_payload, str):
            return error_payload.strip() or None

        if isinstance(error_payload, list):
            for item in error_payload:
                message = GrokProvider._extract_xai_error_message(item)
                if message:
                    return message
            return None

        if not isinstance(error_payload, dict):
            return None

        for key in ("message", "detail", "error_description"):
            value = error_payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        nested_error = error_payload.get("error")
        nested_message = GrokProvider._extract_xai_error_message(nested_error)
        if nested_message:
            return nested_message

        nested_errors = error_payload.get("errors")
        nested_message = GrokProvider._extract_xai_error_message(nested_errors)
        if nested_message:
            return nested_message

        return None

    async def _post_image_request(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}{endpoint}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {self._resolved_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )

        if response.status_code >= 400:
            try:
                error_payload = response.json()
            except Exception:
                error_payload = None
            error_message = self._extract_xai_error_message(error_payload) or response.text
            raise ValueError(f"xAI image request failed ({response.status_code}): {error_message}")

        payload_data = response.json()
        if not isinstance(payload_data, dict):
            raise ValueError("xAI image request returned a non-object payload")
        return payload_data

    @staticmethod
    def _coerce_image_response_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
        for key in ("data", "images"):
            items = payload.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]

        if any(key in payload for key in ("url", "b64_json", "image")):
            return [payload]
        return []

    async def _build_image_generation_message(
        self,
        endpoint: str,
        request_meta: dict[str, Any],
        response_payload: dict[str, Any],
    ) -> Message:
        content_parts: list[dict[str, Any]] = []
        generated_images: list[dict[str, Any]] = []
        revised_prompt = response_payload.get("revised_prompt")

        for item in self._coerce_image_response_items(response_payload):
            if not revised_prompt and isinstance(item.get("revised_prompt"), str):
                revised_prompt = item.get("revised_prompt")

            image_url = item.get("url")
            b64_data = item.get("b64_json") or item.get("image")
            image_info: dict[str, Any] | None = None

            if isinstance(b64_data, str) and b64_data.strip():
                mime_type = self._guess_image_mime_type(b64_data)
                saved = await self._save_generated_image(b64_data, mime_type)
                if saved:
                    image_info = dict(saved["event"]["image"])
                else:
                    image_info = {
                        "url": f"data:{mime_type};base64,{b64_data}",
                        "mime_type": mime_type,
                        "source": "grok_native_fallback",
                    }
            elif isinstance(image_url, str) and image_url.strip():
                image_info = {
                    "url": image_url.strip(),
                    "source": "grok_temporary_url",
                    "temporary": True,
                }

            if not image_info:
                continue

            file_output = self._normalize_image_file_output(item.get("file_output"))
            if file_output:
                image_info["file_output"] = file_output
                if file_output.get("public_url_error"):
                    logger.warning(
                        "[Grok] Imagine public URL creation failed for %s: %s",
                        file_output.get("file_id"),
                        file_output.get("public_url_error"),
                    )

            generated_images.append(image_info)
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": image_info["url"], "detail": "auto"},
                }
            )

        if not content_parts:
            raise ValueError("xAI image response did not contain any images")

        metadata: dict[str, Any] = {
            "image_generation": {
                "model": self.model,
                "endpoint": endpoint,
                "request": request_meta,
                "images": generated_images,
            }
        }
        if isinstance(revised_prompt, str) and revised_prompt.strip():
            metadata["image_generation"]["revised_prompt"] = revised_prompt.strip()

        moderation = response_payload.get("respect_moderation")
        if isinstance(moderation, bool):
            metadata["image_generation"]["respect_moderation"] = moderation

        return Message.assistant(content=content_parts, metadata=metadata)

    async def _ainvoke_image_generation(self, messages: list[Message]) -> Message:
        endpoint, payload, request_meta = self._build_image_request(messages)
        logger.info("[Grok] Using xAI image endpoint %s for model %s", endpoint, self.model)
        response_payload = await self._post_image_request(endpoint, payload)
        return await self._build_image_generation_message(endpoint, request_meta, response_payload)

    async def _astream_image_generation(self, messages: list[Message]) -> AsyncGenerator[dict[str, Any], None]:
        logger.info("[Grok] Image generation models do not support streaming SSE. Emitting final image events only.")
        response_message = await self._ainvoke_image_generation(messages)
        metadata = response_message.metadata or {}
        image_metadata = metadata.get("image_generation") if isinstance(metadata, dict) else None

        emitted = False
        if isinstance(image_metadata, dict):
            for image in image_metadata.get("images", []) or []:
                if isinstance(image, dict) and image.get("url"):
                    emitted = True
                    yield {"type": "image_generation", "image": image}

        if not emitted:
            for image_part in response_message.content or []:
                if not isinstance(image_part, dict) or image_part.get("type") != "image_url":
                    continue
                image_payload = image_part.get("image_url")
                if isinstance(image_payload, dict) and image_payload.get("url"):
                    yield {"type": "image_generation", "image": {"url": image_payload.get("url")}}

        if image_metadata:
            yield {"type": "response_metadata", "image_generation": image_metadata}

    @staticmethod
    def _messages_contain_images(messages: list[dict[str, Any]] | None) -> bool:
        for message in messages or []:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                part_type = str(part.get("type") or "").strip().lower()
                if part_type in {"image", "image_url", "input_image"}:
                    return True
        return False

    @staticmethod
    def _responses_input_contains_images(input_payload: Any) -> bool:
        if isinstance(input_payload, list):
            return any(GrokProvider._responses_input_contains_images(item) for item in input_payload)
        if not isinstance(input_payload, dict):
            return False

        if str(input_payload.get("type") or "").strip().lower() == "input_image":
            return True

        content = input_payload.get("content")
        if isinstance(content, list) and any(GrokProvider._responses_input_contains_images(item) for item in content):
            return True

        output = input_payload.get("output")
        if isinstance(output, list) and any(GrokProvider._responses_input_contains_images(item) for item in output):
            return True

        return False

    @staticmethod
    def _supports_structured_output_with_tools(model_name: str | None = None) -> bool:
        return (model_name or "").strip().lower() in GROK_STRUCTURED_OUTPUT_TOOL_MODELS

    @staticmethod
    def _merge_structured_output_schema(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for key, value in incoming.items():
            if key == "required" and isinstance(value, list):
                existing = merged.get("required")
                required: list[str] = []
                if isinstance(existing, list):
                    required.extend(item for item in existing if isinstance(item, str))
                required.extend(item for item in value if isinstance(item, str) and item not in required)
                merged["required"] = required
                continue

            existing = merged.get(key)
            if isinstance(existing, dict) and isinstance(value, dict):
                merged[key] = GrokProvider._merge_structured_output_schema(existing, value)
                continue

            merged[key] = value

        return merged

    def _sanitize_structured_output_schema(self, schema: Any) -> Any:
        if isinstance(schema, list):
            return [self._sanitize_structured_output_schema(item) for item in schema]
        if not isinstance(schema, dict):
            return schema

        sanitized: dict[str, Any] = {}
        for key, value in schema.items():
            if key in XAI_STRUCTURED_OUTPUT_UNSUPPORTED_SCHEMA_KEYS:
                if key != "allOf":
                    continue
                merged: dict[str, Any] = {}
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            merged = self._merge_structured_output_schema(
                                merged,
                                self._sanitize_structured_output_schema(item),
                            )
                sanitized = self._merge_structured_output_schema(sanitized, merged)
                continue

            sanitized[key] = self._sanitize_structured_output_schema(value)

        return sanitized

    def _prepare_structured_output_schema(self, schema: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(schema, dict):
            return {"type": "object", "properties": {}}

        sanitized = strip_json_schema_defaults(clone_json_value(schema))
        return self._sanitize_structured_output_schema(sanitized)

    def _supports_reasoning_content(self) -> bool:
        return False

    def _supports_reasoning_effort(self) -> bool:
        return self.model in GROK_REASONING_EFFORT_MODELS

    def _is_reasoning_model(self) -> bool:
        return (
            self.supports_capability("reasoning")
            or "reasoning" in self.model
            or self.model in GROK_47_REASONING_MODELS
            or self.model in GROK_46_REASONING_MODELS
            or self.model in GROK_45_REASONING_MODELS
            or self.model in GROK_43_REASONING_MODELS
            or self.model in GROK_420_AUTO_REASONING_MODELS
            or self.model in GROK_420_MULTI_AGENT_MODELS
        )

    def _has_configured_reasoning_effort(self) -> bool:
        processor_config = self._config_scope(self.config)
        reasoning_cfg = processor_config.get("reasoning")
        if not isinstance(reasoning_cfg, dict):
            reasoning_cfg = {}

        for candidate in (
            reasoning_cfg.get("effort"),
            processor_config.get("reasoning_effort"),
            self.config.get("reasoning_effort") if isinstance(self.config, dict) else None,
        ):
            if candidate not in (None, ""):
                return True
        return False

    @staticmethod
    def _is_noop_reasoning_sampling_value(field_name: str, value: Any) -> bool:
        """OpenAI form defaults that do not change sampling.

        Provider switches persist the previous manifest default even when the
        target provider has no such option. Zero penalties and an empty stop
        list are that residue; a non-zero penalty or a real stop sequence is
        an explicit unsupported request.
        """
        if field_name in {"presence_penalty", "frequency_penalty"}:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False
            return float(value) == 0.0
        if field_name == "stop":
            if value is None:
                return True
            if isinstance(value, str):
                return not value.strip()
            if isinstance(value, (list, tuple)):
                return not any(isinstance(item, str) and item.strip() for item in value)
        return False

    def _configured_reasoning_model_unsupported_fields(self) -> list[str]:
        processor_config = self._config_scope(self.config)
        unsupported_fields: list[str] = []
        for field_name in ("presence_penalty", "frequency_penalty", "stop"):
            for scope in (
                processor_config,
                self.config if isinstance(self.config, dict) else None,
            ):
                if not isinstance(scope, dict) or field_name not in scope:
                    continue
                if self._is_noop_reasoning_sampling_value(field_name, scope[field_name]):
                    break
                unsupported_fields.append(field_name)
                break
        return unsupported_fields

    def _drop_unsupported_reasoning_effort(self, responses_kwargs: dict[str, Any]) -> None:
        reasoning_payload = responses_kwargs.get("reasoning")
        if isinstance(reasoning_payload, dict) and "effort" in reasoning_payload:
            reasoning_payload = dict(reasoning_payload)
            reasoning_payload.pop("effort", None)
            if reasoning_payload:
                responses_kwargs["reasoning"] = reasoning_payload
            else:
                responses_kwargs.pop("reasoning", None)
            logger.debug("[Grok] Dropping unsupported reasoning.effort for %s.", self.model)
        if responses_kwargs.pop("reasoning_effort", None) is not None:
            logger.debug("[Grok] Dropping unsupported reasoning_effort for %s.", self.model)

    def _validate_xai_reasoning_request_contract(self, responses_kwargs: dict[str, Any]) -> None:
        reasoning_payload = responses_kwargs.get("reasoning")
        is_reasoning_model = self._is_reasoning_model()
        if (
            is_reasoning_model
            and not self._supports_reasoning_effort()
            and isinstance(reasoning_payload, dict)
            and "effort" in reasoning_payload
        ):
            raise ValueError(
                "xAI reasoning.effort is only supported on grok-4.7, grok-4.6, grok-4.5, "
                "grok-4.3, and grok-4.20-multi-agent."
            )

        if "reasoning_effort" in responses_kwargs and is_reasoning_model and not self._supports_reasoning_effort():
            raise ValueError(
                "xAI reasoning_effort is only supported on grok-4.7, grok-4.6, grok-4.5, "
                "grok-4.3, and grok-4.20-multi-agent."
            )

        if not is_reasoning_model:
            return

        for field_name in ("presence_penalty", "frequency_penalty", "stop"):
            if field_name not in responses_kwargs:
                continue
            if self._is_noop_reasoning_sampling_value(field_name, responses_kwargs[field_name]):
                responses_kwargs.pop(field_name, None)
                logger.debug(
                    "[Grok] Dropping no-op %s for reasoning model %s.",
                    field_name,
                    self.model,
                )

        unsupported_fields = self._configured_reasoning_model_unsupported_fields()
        for field_name in ("presence_penalty", "frequency_penalty", "stop"):
            if field_name in responses_kwargs and field_name not in unsupported_fields:
                unsupported_fields.append(field_name)
        if unsupported_fields:
            field_list = ", ".join(unsupported_fields)
            raise ValueError(f"xAI reasoning models do not support: {field_list}.")

    def _responses_config(self) -> dict[str, Any]:
        responses_cfg = self._config_scope(self.config).get("responses")
        if isinstance(responses_cfg, dict):
            return responses_cfg
        return {}

    def _get_reasoning_effort(self) -> str | None:
        if not self._supports_reasoning_effort():
            return None

        processor_config = self._config_scope(self.config)
        reasoning_cfg = processor_config.get("reasoning")
        if not isinstance(reasoning_cfg, dict):
            reasoning_cfg = {}

        for candidate in (reasoning_cfg.get("effort"), processor_config.get("reasoning_effort")):
            normalized = str(candidate or "").strip().lower()
            if self.model in GROK_420_MULTI_AGENT_MODELS:
                if normalized in GROK_MULTI_AGENT_REASONING_EFFORTS:
                    return normalized
                continue
            if self.model in GROK_47_REASONING_MODELS or self.model in GROK_46_REASONING_MODELS:
                efforts = (
                    GROK_47_REASONING_EFFORTS
                    if self.model in GROK_47_REASONING_MODELS
                    else GROK_46_REASONING_EFFORTS
                )
                if normalized in efforts:
                    return normalized
                if normalized == "none":
                    # grok-4.7/4.6은 reasoning을 끌 수 없다. none의 의도(최소 추론)에
                    # 가장 가까운 지원 값으로 클램프한다.
                    logger.warning(
                        "[Grok] %s does not support reasoning.effort=none; clamping to low.",
                        self.model,
                    )
                    return "low"
                continue
            if self.model in GROK_45_REASONING_MODELS:
                if normalized in GROK_45_REASONING_EFFORTS:
                    return normalized
                if normalized == "none":
                    # grok-4.5는 none을 지원하지 않는다. none의 의도(최소 추론)에
                    # 가장 가까운 지원 값으로 클램프한다.
                    logger.warning(
                        "[Grok] grok-4.5 does not support reasoning.effort=none; clamping to low."
                    )
                    return "low"
                continue
            if self.model in GROK_43_REASONING_MODELS and normalized in GROK_43_REASONING_EFFORTS:
                return normalized
        if self.model in GROK_420_MULTI_AGENT_MODELS:
            return None
        if self.model in GROK_47_REASONING_MODELS:
            return GROK_47_DEFAULT_REASONING_EFFORT
        if self.model in GROK_46_REASONING_MODELS:
            return GROK_46_DEFAULT_REASONING_EFFORT
        if self.model in GROK_45_REASONING_MODELS:
            return GROK_45_DEFAULT_REASONING_EFFORT
        return DEFAULT_REASONING_EFFORT

    def _resolve_store_flag(self) -> bool | None:
        processor_config = self._config_scope(self.config)
        responses_cfg = self._responses_config()
        for candidate in (
            responses_cfg.get("store"),
            processor_config.get("store"),
            self.config.get("store") if isinstance(self.config, dict) else None,
        ):
            if candidate is None:
                continue
            return bool(candidate)
        return None

    def _resolve_service_tier(self) -> str | None:
        """xAI Priority Processing: service_tier=default|priority passthrough."""
        processor_config = self._config_scope(self.config)
        responses_cfg = self._responses_config()

        for candidate in (
            responses_cfg.get("service_tier"),
            processor_config.get("service_tier"),
            self.config.get("service_tier") if isinstance(self.config, dict) else None,
        ):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip().lower()
            if normalized in {"default", "priority"}:
                # default는 필드 생략과 동일하므로 전송하지 않는다.
                return normalized if normalized == "priority" else None
            logger.warning(
                "[Grok] Ignoring unsupported service_tier=%s (expected default or priority)",
                candidate,
            )
        return None

    def _resolve_max_turns(self) -> int | None:
        processor_config = self._config_scope(self.config)
        responses_cfg = self._responses_config()

        for candidate in (
            responses_cfg.get("max_turns"),
            processor_config.get("max_turns"),
            self.config.get("max_turns") if isinstance(self.config, dict) else None,
        ):
            if candidate is None or isinstance(candidate, bool):
                continue
            try:
                normalized = int(candidate)
            except (TypeError, ValueError):
                logger.warning("[Grok] Ignoring non-integer max_turns candidate: %s", candidate)
                continue
            if normalized > 0:
                return normalized
            logger.warning("[Grok] Ignoring non-positive max_turns candidate: %s", candidate)

        return None

    def _resolve_prompt_cache_key(self) -> str | None:
        if getattr(self, "_semantic_stable_prefix_cache_disabled", False):
            return None
        processor_config = self._config_scope(self.config)
        responses_cfg = self._responses_config()

        for candidate in (
            responses_cfg.get("prompt_cache_key"),
            processor_config.get("prompt_cache_key"),
            self.config.get("prompt_cache_key") if isinstance(self.config, dict) else None,
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

        return None

    def _should_include_encrypted_reasoning_content(self) -> bool:
        processor_config = self._config_scope(self.config)
        responses_cfg = self._responses_config()
        reasoning_cfg = processor_config.get("reasoning")
        if not isinstance(reasoning_cfg, dict):
            reasoning_cfg = {}

        for existing_include in (responses_cfg.get("include"), processor_config.get("include")):
            if isinstance(existing_include, list) and XAI_ENCRYPTED_REASONING_INCLUDE in existing_include:
                return True

        for candidate in (
            responses_cfg.get("use_encrypted_content"),
            responses_cfg.get("include_encrypted_reasoning_content"),
            processor_config.get("use_encrypted_content"),
            processor_config.get("include_encrypted_reasoning_content"),
            reasoning_cfg.get("use_encrypted_content"),
            reasoning_cfg.get("include_encrypted_reasoning_content"),
            reasoning_cfg.get("return_encrypted_content"),
        ):
            if candidate is None:
                continue
            return bool(candidate)
        return False

    def _normalize_xai_responses_include_values(self, raw_include: Any) -> list[str]:
        include_values: list[str] = []
        if isinstance(raw_include, str):
            raw_items = [raw_include]
        elif isinstance(raw_include, list):
            raw_items = [item for item in raw_include if isinstance(item, str)]
        else:
            raw_items = []

        for raw_item in raw_items:
            include_name = raw_item.strip()
            if not include_name:
                continue

            normalized_name = XAI_RESPONSES_INCLUDE_ALIAS_MAP.get(include_name, include_name)
            if normalized_name is None:
                logger.debug("[Grok] Dropping include alias '%s' because xAI Responses returns it without include.", include_name)
                continue
            if normalized_name not in include_values:
                include_values.append(normalized_name)

        return include_values

    def _should_use_responses_api(self, messages: list[Any] | None = None) -> bool:
        _ = messages
        return True

    def _should_use_previous_response_id(self, messages: list[dict[str, Any]] | None) -> bool:
        if not self.config.get("previous_response_id"):
            return False
        if self.config.get("disable_previous_response_id"):
            logger.info("[Grok] previous_response_id optimization explicitly disabled by config.")
            return False

        store_flag = self._resolve_store_flag()
        if store_flag is False:
            logger.info("[Grok] previous_response_id optimization disabled because store=false.")
            return False

        optimization_enabled = self._responses_config().get(
            "enable_previous_response_id_optimization",
            self.config.get("enable_previous_response_id_optimization", True),
        )
        if optimization_enabled is False:
            logger.info("[Grok] previous_response_id optimization explicitly disabled.")
            return False

        allow_custom = bool(self.config.get("allow_previous_response_id_on_custom_base_url"))
        base_url = self._extract_base_url()
        if base_url and not allow_custom:
            try:
                host = (urlparse(base_url).hostname or "").lower()
            except Exception:
                host = ""
            if host and host not in {"api.x.ai"}:
                logger.info(
                    "[Grok] Disabling previous_response_id optimization on custom base_url '%s'.",
                    host,
                )
                return False

        non_system_messages = [
            message
            for message in (messages or [])
            if isinstance(message, dict) and message.get("role") != "system"
        ]
        last_assistant_idx = -1
        for index, message in enumerate(non_system_messages):
            if message.get("role") == "assistant":
                last_assistant_idx = index
        for message in non_system_messages[last_assistant_idx + 1 :]:
            if isinstance(message, dict) and message.get("role") == "tool":
                logger.info(
                    "[Grok] New tool result detected after latest assistant boundary. "
                    "Disabling previous_response_id optimization."
                )
                return False
        if self._messages_contain_images(messages):
            logger.info("[Grok] Image input detected. Disabling previous_response_id optimization.")
            return False

        return True

    @staticmethod
    def _normalize_xai_instruction_text(value: Any) -> str | None:
        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        if isinstance(value, list):
            parts: list[str] = []
            for item in value:
                if isinstance(item, str) and item.strip():
                    parts.append(item.strip())
                elif isinstance(item, dict):
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        parts.append(text.strip())
            normalized = "\n\n".join(parts).strip()
            return normalized or None
        return None

    @staticmethod
    def _xai_input_item_text(item: Any) -> str | None:
        if not isinstance(item, dict):
            return None
        content = item.get("content")
        if isinstance(content, str):
            normalized = content.strip()
            return normalized or None
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, str) and part.strip():
                    parts.append(part.strip())
                elif isinstance(part, dict):
                    text = part.get("text")
                    if isinstance(text, str) and text.strip():
                        parts.append(text.strip())
            normalized = "\n\n".join(parts).strip()
            return normalized or None
        return None

    def _prepend_xai_system_instruction(self, responses_kwargs: dict[str, Any], instruction_text: str) -> None:
        input_payload = responses_kwargs.get("input")
        if not isinstance(input_payload, list):
            return

        for item in input_payload:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role == "system" and self._xai_input_item_text(item) == instruction_text:
                return

        input_payload.insert(0, {"role": "system", "content": instruction_text})

    def _prepare_responses_kwargs(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> dict[str, Any]:
        responses_kwargs = super()._prepare_responses_kwargs(
            kwargs,
            allow_previous_response_id=allow_previous_response_id,
        )

        has_image_input = self._responses_input_contains_images(responses_kwargs.get("input"))
        if has_image_input:
            if responses_kwargs.pop("previous_response_id", None):
                logger.info("[Grok] Removed previous_response_id because image inputs should not rely on server history.")

        instruction_text = self._normalize_xai_instruction_text(responses_kwargs.pop("instructions", None))
        if instruction_text:
            self._prepend_xai_system_instruction(responses_kwargs, instruction_text)

        store_flag = self._resolve_store_flag()
        if has_image_input:
            responses_kwargs["store"] = False
            logger.info("[Grok] Forced store=false for image input request (xAI image understanding compatibility).")
        elif store_flag is not None:
            responses_kwargs["store"] = store_flag

        max_turns = self._resolve_max_turns()
        prompt_cache_key = self._resolve_prompt_cache_key()
        if prompt_cache_key:
            responses_kwargs["prompt_cache_key"] = prompt_cache_key

        service_tier = self._resolve_service_tier()
        if service_tier and "service_tier" not in responses_kwargs:
            responses_kwargs["service_tier"] = service_tier

        if max_turns is not None:
            # xAI exposes max_turns as a Responses body extension, but the
            # OpenAI-compatible SDK does not declare it as a typed create()
            # argument. Keep the provider-specific field on the wire without
            # leaking an unsupported root kwarg into AsyncResponses.create.
            self._merge_responses_extra_body(responses_kwargs, {"max_turns": max_turns})

        include_values = self._normalize_xai_responses_include_values(responses_kwargs.get("include"))

        if self._should_include_encrypted_reasoning_content() and XAI_ENCRYPTED_REASONING_INCLUDE not in include_values:
            include_values.append(XAI_ENCRYPTED_REASONING_INCLUDE)

        if include_values:
            responses_kwargs["include"] = include_values
        else:
            responses_kwargs.pop("include", None)

        reasoning_effort = self._get_reasoning_effort()
        if self._supports_reasoning_effort():
            reasoning_payload = responses_kwargs.get("reasoning")
            if not isinstance(reasoning_payload, dict):
                reasoning_payload = {}
            if reasoning_effort:
                reasoning_payload.setdefault("effort", reasoning_effort)
            if reasoning_payload:
                responses_kwargs["reasoning"] = reasoning_payload
        elif not self._supports_reasoning_effort():
            self._drop_unsupported_reasoning_effort(responses_kwargs)
        self._validate_xai_reasoning_request_contract(responses_kwargs)

        responses_kwargs.pop("reasoning_effort", None)
        if self._is_reasoning_model():
            for param_name in ("presence_penalty", "frequency_penalty", "stop"):
                responses_kwargs.pop(param_name, None)

        return responses_kwargs

    def _observe_pricing_conditions(self, response: Any = None) -> dict[str, Any]:
        """Record the priced properties xAI actually served this request under.

        Read from the RESPONSE rather than the request because that is where the
        billing truth is: priority is charged only when the response confirms the
        tier (the contract the ``service_tier`` passthrough above exists to honor),
        and a server-side tool is charged only when one actually ran.
        """

        # This path is the synchronous Responses API; a batch submission would be a
        # different call that would have to record its own value.
        observations: dict[str, Any] = {"batch": False}

        if response is not None:
            served_tier = self._get_attr_or_item(response, "service_tier")
            observations["priority"] = (
                isinstance(served_tier, str) and served_tier.strip().lower() == "priority"
            )

            observations["server_side_tools"] = bool(
                self._normalize_server_side_tool_usage(
                    self._get_attr_or_item(response, "server_side_tool_usage")
                )
                or self._normalize_server_side_tool_calls(
                    self._get_attr_or_item(response, "tool_calls")
                )
            )

        return normalize_request_conditions(observations, provider="grok")

    def _json_reasoning_summary(self, raw_summary: Any) -> list[object]:
        """Keep only JSON-safe reasoning summary items.

        xAI Responses returns summary as SDK objects. Message metadata is later
        snapshotted by compaction with an isolation-enforcing clone that rejects
        unknown object types, so a raw Summary must never enter that metadata.
        """

        if raw_summary in (None, "", []):
            return []
        normalized = to_json_compatible(raw_summary)
        if not isinstance(normalized, list):
            return []
        return [
            item
            for item in normalized
            if not (
                isinstance(item, dict)
                and set(item) == {"_non_serializable_type"}
            )
        ]

    def _extract_xai_encrypted_reasoning(self, response: Any) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []

        for item in self._get_attr_or_item(response, "output", []) or []:
            if self._get_attr_or_item(item, "type") != "reasoning":
                continue

            encrypted_content = self._get_attr_or_item(item, "encrypted_content")
            if not isinstance(encrypted_content, str) or not encrypted_content.strip():
                continue

            payloads.append(
                {
                    "id": self._get_attr_or_item(item, "id"),
                    "status": self._get_attr_or_item(item, "status"),
                    "encrypted_content": encrypted_content,
                    "summary": self._json_reasoning_summary(
                        self._get_attr_or_item(item, "summary", [])
                    ),
                }
            )

        return payloads

    def _parse_responses_result(
        self,
        response: Any,
        *,
        preserve_output_text_identity: bool = False,
    ) -> tuple[str | list[dict[str, Any]], list[dict[str, Any]] | None, dict[str, Any] | None]:
        content, tool_calls, metadata = super()._parse_responses_result(
            response,
            preserve_output_text_identity=preserve_output_text_identity,
        )

        usage = self._normalize_response_usage(self._get_attr_or_item(response, "usage"))
        if usage:
            metadata = dict(metadata or {})
            metadata["usage"] = usage

            pricing_conditions = self._observe_pricing_conditions(response)
            if pricing_conditions:
                metadata["request_pricing_conditions"] = pricing_conditions

        encrypted_reasoning = self._extract_xai_encrypted_reasoning(response)
        if encrypted_reasoning:
            metadata = dict(metadata or {})
            metadata["xai_encrypted_reasoning"] = encrypted_reasoning

        server_side_tool_usage = self._normalize_server_side_tool_usage(
            self._get_attr_or_item(response, "server_side_tool_usage")
        )
        if server_side_tool_usage:
            metadata = dict(metadata or {})
            metadata["server_side_tool_usage"] = server_side_tool_usage

        # Priority Processing 과금 확인 계약: priority 요금은 응답이 priority를
        # 확인했을 때만 청구되므로 실제 서빙된 tier를 그대로 노출한다.
        service_tier = self._get_attr_or_item(response, "service_tier")
        if isinstance(service_tier, str) and service_tier.strip():
            metadata = dict(metadata or {})
            metadata["service_tier"] = service_tier.strip()

        server_side_tool_calls = self._normalize_server_side_tool_calls(self._get_attr_or_item(response, "tool_calls"))
        if server_side_tool_calls:
            metadata = dict(metadata or {})
            metadata["server_side_tool_calls"] = server_side_tool_calls
            server_side_native_tools = self._coerce_server_side_tool_calls_to_native_events(server_side_tool_calls)
            if server_side_native_tools:
                existing_native_tools = metadata.get("native_tools")
                metadata["native_tools"] = [
                    *(existing_native_tools if isinstance(existing_native_tools, list) else []),
                    *server_side_native_tools,
                ]

        return content, tool_calls, metadata if metadata else None

    def _build_mcp_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        event = super()._build_mcp_native_tool_event(item)
        if event:
            event["provider"] = "grok"
        return event

    def _build_grok_web_search_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_web_search_config = processor_config.get("web_search")
        web_search_config = raw_web_search_config if isinstance(raw_web_search_config, dict) else {}

        enabled = coerce_optional_bool_flag(web_search_config.get("enabled"))
        if enabled is None:
            enabled = coerce_optional_bool_flag(processor_config.get("use_web_search"))
        if enabled is None:
            enabled = bool(web_search_config)
        if not enabled:
            return None

        tool: dict[str, Any] = {"type": "web_search"}

        raw_filters = web_search_config.get("filters")
        filters = raw_filters if isinstance(raw_filters, dict) else {}
        flat_filters = processor_config.get("web_search_filters")
        if not filters and isinstance(flat_filters, dict):
            filters = flat_filters

        allowed_domains = self._normalize_allowed_domains(
            filters.get("allowed_domains", processor_config.get("web_search_allowed_domains"))
        )[:XAI_WEB_SEARCH_MAX_DOMAIN_FILTERS]
        excluded_domains = self._normalize_allowed_domains(
            filters.get("excluded_domains", processor_config.get("web_search_excluded_domains"))
        )[:XAI_WEB_SEARCH_MAX_DOMAIN_FILTERS]

        if allowed_domains and excluded_domains:
            raise ValueError("xAI web_search allowed_domains and excluded_domains cannot be set together")

        if allowed_domains or excluded_domains:
            tool_filters: dict[str, Any] = {}
            if allowed_domains:
                tool_filters["allowed_domains"] = allowed_domains
            if excluded_domains:
                tool_filters["excluded_domains"] = excluded_domains
            tool["filters"] = tool_filters

        enable_image_understanding = coerce_optional_bool_flag(
            web_search_config.get(
                "enable_image_understanding",
                processor_config.get("web_search_enable_image_understanding"),
            )
        )
        if enable_image_understanding is True:
            tool["enable_image_understanding"] = True

        return tool

    @staticmethod
    def _normalize_x_handle_list(raw_handles: Any) -> list[str]:
        if not isinstance(raw_handles, list):
            return []

        normalized: list[str] = []
        seen: set[str] = set()
        for raw_handle in raw_handles:
            if not isinstance(raw_handle, str):
                continue
            handle = raw_handle.strip().lstrip("@").strip()
            if not handle:
                continue
            dedupe_key = handle.lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            normalized.append(handle)
        return normalized

    @staticmethod
    def _normalize_x_search_date(raw_value: Any) -> str | None:
        if isinstance(raw_value, datetime):
            return raw_value.date().isoformat()
        if isinstance(raw_value, date):
            return raw_value.isoformat()
        if not isinstance(raw_value, str) or not raw_value.strip():
            return None

        candidate = raw_value.strip()
        try:
            return date.fromisoformat(candidate).isoformat()
        except ValueError:
            pass

        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            logger.warning("[Grok] Ignoring invalid x_search date value: %s", raw_value)
            return None

    def _build_grok_x_search_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_x_search_config = processor_config.get("x_search")
        x_search_config = raw_x_search_config if isinstance(raw_x_search_config, dict) else {}

        enabled = coerce_optional_bool_flag(x_search_config.get("enabled"))
        if enabled is None:
            enabled = coerce_optional_bool_flag(processor_config.get("use_x_search"))
        if enabled is None:
            enabled = bool(x_search_config)
        if not enabled:
            return None

        tool: dict[str, Any] = {"type": "x_search"}

        allowed_x_handles = self._normalize_x_handle_list(
            x_search_config.get("allowed_x_handles", processor_config.get("x_search_allowed_x_handles"))
        )[:XAI_X_SEARCH_MAX_HANDLE_FILTERS]
        excluded_x_handles = self._normalize_x_handle_list(
            x_search_config.get("excluded_x_handles", processor_config.get("x_search_excluded_x_handles"))
        )[:XAI_X_SEARCH_MAX_HANDLE_FILTERS]

        if allowed_x_handles and excluded_x_handles:
            raise ValueError("xAI x_search allowed_x_handles and excluded_x_handles cannot be set together")

        if allowed_x_handles:
            tool["allowed_x_handles"] = allowed_x_handles
        if excluded_x_handles:
            tool["excluded_x_handles"] = excluded_x_handles

        from_date_value = self._normalize_x_search_date(
            x_search_config.get("from_date", processor_config.get("x_search_from_date"))
        )
        if from_date_value:
            tool["from_date"] = from_date_value

        to_date_value = self._normalize_x_search_date(
            x_search_config.get("to_date", processor_config.get("x_search_to_date"))
        )
        if to_date_value:
            tool["to_date"] = to_date_value

        for media in ("image", "video"):
            field = f"enable_{media}_understanding"
            enabled_media = coerce_optional_bool_flag(
                x_search_config.get(field, processor_config.get(f"x_search_{field}"))
            )
            if enabled_media is True:
                tool[field] = True

        return tool

    def _normalize_mcp_tool_definition(self, raw_config: Any) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        server_url = raw_config.get("server_url")
        normalized_server_url = server_url.strip() if isinstance(server_url, str) and server_url.strip() else None
        if not normalized_server_url:
            return None

        server_label = raw_config.get("server_label")
        normalized_server_label = server_label.strip() if isinstance(server_label, str) and server_label.strip() else None
        if not normalized_server_label:
            parsed = urlparse(normalized_server_url)
            host = (parsed.netloc or parsed.path or "").strip().rstrip("/")
            if host:
                normalized_server_label = host

        server_description = raw_config.get("server_description")
        normalized_server_description = (
            server_description.strip()
            if isinstance(server_description, str) and server_description.strip()
            else None
        )

        authorization = raw_config.get("authorization")
        normalized_authorization = authorization.strip() if isinstance(authorization, str) and authorization.strip() else None

        normalized: dict[str, Any] = {"type": "mcp", "server_url": normalized_server_url}
        if normalized_server_label:
            normalized["server_label"] = normalized_server_label
        if normalized_server_description:
            normalized["server_description"] = normalized_server_description
        if normalized_authorization:
            normalized["authorization"] = normalized_authorization

        allowed_tool_names = self._normalize_string_list(raw_config.get("allowed_tool_names"))
        if not allowed_tool_names:
            legacy_allowed_tools = self._normalize_mcp_tool_filter(raw_config.get("allowed_tools"))
            if isinstance(legacy_allowed_tools, list):
                allowed_tool_names = legacy_allowed_tools
            elif isinstance(legacy_allowed_tools, dict):
                allowed_tool_names = self._normalize_string_list(legacy_allowed_tools.get("tool_names"))
        if allowed_tool_names:
            normalized["allowed_tool_names"] = allowed_tool_names

        extra_headers = self._normalize_mcp_headers(raw_config.get("extra_headers"))
        if not extra_headers:
            extra_headers = self._normalize_mcp_headers(raw_config.get("headers"))
        if extra_headers:
            normalized["extra_headers"] = extra_headers

        if raw_config.get("connector_id"):
            logger.warning("[Grok] Ignoring unsupported xAI MCP connector_id; remote server_url is required")
        if raw_config.get("require_approval"):
            logger.warning("[Grok] Ignoring unsupported xAI MCP require_approval")

        return normalized

    def _build_mcp_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_mcp_config = processor_config.get("mcp")
        nested_mcp_config = raw_mcp_config if isinstance(raw_mcp_config, dict) else {}
        flat_mcp_config = processor_config.get("mcp_config")
        legacy_mcp_config = flat_mcp_config if isinstance(flat_mcp_config, dict) else {}

        enabled = coerce_optional_bool_flag(nested_mcp_config.get("enabled"))
        if enabled is None:
            enabled = coerce_optional_bool_flag(processor_config.get("use_mcp"))
        if enabled is None:
            enabled = bool(nested_mcp_config or legacy_mcp_config)
        if not enabled:
            return None

        merged: dict[str, Any] = dict(legacy_mcp_config)
        for key, value in nested_mcp_config.items():
            if key == "enabled":
                continue
            merged[key] = value

        return self._normalize_mcp_tool_definition(merged)

    def _build_native_tools_from_config(self) -> list[dict[str, Any]]:
        native_tools: list[dict[str, Any]] = []
        processor_config = self._config_scope(self.config)

        web_search_tool = self._build_grok_web_search_tool_from_config(processor_config)
        if web_search_tool:
            native_tools.append(web_search_tool)
            logger.info("[Grok] Native tool enabled: web_search")

        x_search_tool = self._build_grok_x_search_tool_from_config(processor_config)
        if x_search_tool:
            native_tools.append(x_search_tool)
            logger.info("[Grok] Native tool enabled: x_search")

        file_search_tool = self._build_file_search_tool_from_config(processor_config)
        if file_search_tool:
            native_tools.append(file_search_tool)
            logger.info(
                "[Grok] Native tool enabled: file_search (stores: %s)",
                file_search_tool.get("vector_store_ids"),
            )

        if processor_config.get("use_code_execution"):
            native_tools.append({"type": "code_execution"})
            logger.info("[Grok] Native tool enabled: code_execution")

        if processor_config.get("use_collections_search"):
            collections = processor_config.get("collections") or processor_config.get("collections_ids") or []
            if isinstance(collections, list) and collections:
                native_tools.append({"type": "collections_search", "collections": collections})
                logger.info("[Grok] Native tool enabled: collections_search (%s collections)", len(collections))

        mcp_tool = self._build_mcp_tool_from_config(processor_config)
        if mcp_tool:
            native_tools.append(mcp_tool)
            logger.info("[Grok] Native tool enabled: mcp")

        return native_tools

    @staticmethod
    def _normalize_xai_tool_parameter_root_unions(schema: Any, *, is_root: bool = True) -> Any:
        """Make xAI client-tool root unions explicitly object-typed.

        xAI rejects a root ``oneOf``/``anyOf`` when any branch can be read as a
        non-object schema. JSON Schema allows assertion-only branches such as
        ``{"required": ["target_ai_id"]}``, but xAI requires those root
        branches to declare ``type=object`` explicitly.

        Keep this as a Grok/xAI dialect rule: the shared sanitizer intentionally
        preserves tool-authored combiners and other providers may accept the
        original schema unchanged.
        """
        if isinstance(schema, list):
            return [
                GrokProvider._normalize_xai_tool_parameter_root_unions(item, is_root=False)
                for item in schema
            ]
        if not isinstance(schema, dict):
            return schema

        normalized = {
            key: GrokProvider._normalize_xai_tool_parameter_root_unions(value, is_root=False)
            for key, value in schema.items()
        }
        if not is_root:
            return normalized

        for combiner in ("oneOf", "anyOf"):
            branches = normalized.get(combiner)
            if not isinstance(branches, list):
                continue
            normalized_branches: list[Any] = []
            for branch in branches:
                if not isinstance(branch, dict):
                    normalized_branches.append(branch)
                    continue
                normalized_branch = dict(branch)
                if normalized_branch.get("type") is None and any(
                    key in normalized_branch
                    for key in (
                        "properties",
                        "required",
                        "additionalProperties",
                        "minProperties",
                        "maxProperties",
                    )
                ):
                    normalized_branch["type"] = "object"
                normalized_branches.append(normalized_branch)
            normalized[combiner] = normalized_branches

        return normalized

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        if isinstance(tool, dict):
            tool_type = tool.get("type")
            if tool_type == XAI_CODE_EXECUTION_WIRE_TYPE:
                return {"type": "code_execution"}
            if tool_type in GROK_NATIVE_TOOLS:
                return tool

        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return {}

        parameters = utcp_tool.get("inputs", {"type": "object", "properties": {}})
        sanitized_parameters = self._sanitize_openai_function_parameters(
            parameters if isinstance(parameters, dict) else None,
            tool_name=utcp_tool.get("name", "unknown"),
        )
        return {
            "type": "function",
            "function": {
                "name": utcp_tool.get("name", ""),
                "description": utcp_tool.get("description", ""),
                "parameters": self._normalize_xai_tool_parameter_root_unions(
                    sanitized_parameters
                ),
            },
        }

    def _convert_tools_for_responses_api(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted = super()._convert_tools_for_responses_api(tools)

        wire_tools: list[dict[str, Any]] = []
        for tool in converted:
            if not isinstance(tool, dict):
                wire_tools.append(tool)
                continue

            if tool.get("type") == "code_execution":
                wire_tool = dict(tool)
                wire_tool["type"] = XAI_CODE_EXECUTION_WIRE_TYPE
                wire_tools.append(wire_tool)
                continue

            wire_tools.append(tool)

        return wire_tools

    def bind_tools(self, tools: list[dict[str, Any]]):
        return bind_tools_into_config(self, tools)

    def _convert_messages_for_api(self, messages: list[Any]) -> list[dict[str, Any]]:
        return self._build_messages(messages)

    def _normalize_response_usage(self, usage: Any) -> dict[str, int]:
        if not usage:
            return {}

        prompt_tokens = self._get_attr_or_item(usage, "prompt_tokens")
        if prompt_tokens is None:
            prompt_tokens = self._get_attr_or_item(usage, "input_tokens", 0)

        completion_tokens = self._get_attr_or_item(usage, "completion_tokens")
        if completion_tokens is None:
            completion_tokens = self._get_attr_or_item(usage, "output_tokens", 0)

        total_tokens = self._get_attr_or_item(usage, "total_tokens")
        if total_tokens is None:
            total_tokens = int(prompt_tokens or 0) + int(completion_tokens or 0)

        cached_tokens = 0
        for details_key in ("prompt_tokens_details", "input_tokens_details"):
            details = self._get_attr_or_item(usage, details_key)
            if details:
                cached_tokens = self._get_attr_or_item(details, "cached_tokens", 0) or cached_tokens

        reasoning_tokens = self._get_attr_or_item(usage, "reasoning_tokens")
        if reasoning_tokens is None:
            output_details = self._get_attr_or_item(usage, "output_tokens_details")
            if output_details:
                reasoning_tokens = self._get_attr_or_item(output_details, "reasoning_tokens", 0)

        normalized = {
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "total_tokens": int(total_tokens or 0),
            "cached_tokens": int(cached_tokens or 0),
        }
        if reasoning_tokens is not None:
            normalized["reasoning_tokens"] = int(reasoning_tokens or 0)

        prompt_text_tokens = self._normalize_optional_usage_int(
            self._get_attr_or_item(usage, "prompt_text_tokens"),
            self._get_attr_or_item(usage, "input_text_tokens"),
        )
        if prompt_text_tokens is not None:
            normalized["prompt_text_tokens"] = prompt_text_tokens

        prompt_image_tokens = self._normalize_optional_usage_int(
            self._get_attr_or_item(usage, "prompt_image_tokens"),
            self._get_attr_or_item(usage, "input_image_tokens"),
        )
        if prompt_image_tokens is not None:
            normalized["prompt_image_tokens"] = prompt_image_tokens

        cached_prompt_text_tokens = self._normalize_optional_usage_int(
            self._get_attr_or_item(usage, "cached_prompt_text_tokens")
        )
        if cached_prompt_text_tokens is None:
            for details_key in ("prompt_tokens_details", "input_tokens_details"):
                details = self._get_attr_or_item(usage, details_key)
                cached_prompt_text_tokens = self._normalize_optional_usage_int(
                    self._get_attr_or_item(details, "cached_text_tokens")
                )
                if cached_prompt_text_tokens is not None:
                    break
        if cached_prompt_text_tokens is not None:
            normalized["cached_prompt_text_tokens"] = cached_prompt_text_tokens

        return normalized

    @staticmethod
    def _normalize_optional_usage_int(*candidates: Any) -> int | None:
        for candidate in candidates:
            if candidate is None or isinstance(candidate, bool):
                continue
            try:
                return int(candidate)
            except (TypeError, ValueError):
                continue
        return None

    def _normalize_server_side_tool_usage(self, raw_usage: Any) -> dict[str, int]:
        if not isinstance(raw_usage, dict):
            return {}

        normalized: dict[str, int] = {}
        for raw_name, raw_count in raw_usage.items():
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue

            count = self._normalize_optional_usage_int(raw_count)
            if count is None or count < 0:
                continue

            normalized[raw_name.strip()] = count

        return normalized

    @staticmethod
    def _server_side_tool_usage_observability(tool_name: str) -> str:
        if tool_name in {"web_search", "x_search", "collections_search"}:
            return "opaque"
        return "provider_usage"

    @staticmethod
    def _server_side_tool_attribution_provider(tool_name: str) -> str | None:
        if tool_name == "x_search":
            return "x"
        if tool_name == "web_search":
            return "unknown"
        return None

    @staticmethod
    def _map_server_side_tool_call_name(raw_name: Any, raw_type: Any = None) -> str | None:
        candidates = [raw_name, raw_type]
        for candidate in candidates:
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip()
            mapped = {
                "browse_page": "web_search",
                "web_search": "web_search",
                "web_search_call": "web_search",
                "x_user_search": "x_search",
                "x_search": "x_search",
                "x_search_call": "x_search",
                "code_interpreter": "code_execution",
                "code_execution": "code_execution",
                "code_interpreter_call": "code_execution",
                "collections_search": "collections_search",
                "collections_search_call": "collections_search",
                "file_search": "file_search",
                "file_search_call": "file_search",
                "attachment_search_call": "file_search",
                "mcp": "mcp",
                "mcp_call": "mcp",
            }.get(normalized)
            if mapped:
                return mapped
        return None

    def _coerce_server_side_tool_calls_to_native_events(self, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        native_events: list[dict[str, Any]] = []
        for tool_call in tool_calls:
            function_payload = self._get_attr_or_item(tool_call, "function")
            function_name = self._get_attr_or_item(function_payload, "name") or self._get_attr_or_item(tool_call, "name")
            raw_type = self._get_attr_or_item(tool_call, "type")
            tool_name = self._map_server_side_tool_call_name(function_name, raw_type)
            if not tool_name:
                continue

            tool_id = self._get_attr_or_item(tool_call, "id") or self._get_attr_or_item(tool_call, "call_id")
            status = self._get_attr_or_item(tool_call, "status") or "completed"
            arguments = self._get_attr_or_item(function_payload, "arguments")
            data: dict[str, Any] = {
                "status": status,
            }
            if tool_id is not None:
                data["item_id"] = tool_id
                data["tool_id"] = tool_id
            if isinstance(function_name, str) and function_name.strip():
                data["function_name"] = function_name.strip()
            parsed_arguments = self._parse_jsonish_payload(arguments)
            if parsed_arguments is not None:
                data["arguments"] = parsed_arguments

            event: dict[str, Any] = {
                "type": "native_tool_result",
                "tool_name": tool_name,
                "provider": "grok",
                "native_tool_provider": "grok",
                "provider_native_tool_name": (
                    function_name.strip()
                    if isinstance(function_name, str) and function_name.strip()
                    else raw_type
                ),
                "usage_observability": self._server_side_tool_usage_observability(tool_name),
                "data": data,
            }
            attribution_provider = self._server_side_tool_attribution_provider(tool_name)
            if attribution_provider:
                event["attribution_provider"] = attribution_provider
            native_events.append(event)
        return native_events

    def _normalize_server_side_tool_calls(self, raw_tool_calls: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_tool_calls, list):
            return []

        normalized_calls: list[dict[str, Any]] = []
        for raw_tool_call in raw_tool_calls:
            function_payload = self._get_attr_or_item(raw_tool_call, "function")
            tool_name = self._get_attr_or_item(function_payload, "name") or self._get_attr_or_item(raw_tool_call, "name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                continue

            normalized_call: dict[str, Any] = {
                "function": {
                    "name": tool_name.strip(),
                    "arguments": self._parse_jsonish_payload(
                        self._get_attr_or_item(function_payload, "arguments")
                        if function_payload is not None
                        else self._get_attr_or_item(raw_tool_call, "arguments")
                    ),
                }
            }

            for key in ("id", "type", "status"):
                value = self._get_attr_or_item(raw_tool_call, key)
                if value is not None:
                    normalized_call[key] = value

            normalized_calls.append(normalized_call)

        return normalized_calls
