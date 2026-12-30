"""Google Gemini provider built on the new google-genai SDK."""

import asyncio
import base64
import hashlib
import json
import logging
import os
import tempfile
import time
import warnings
from collections.abc import AsyncGenerator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from kait_os_main.core.common.backoff import compute_backoff_delay
from kait_os_main.core.common.enums import ContentPartType, SegmentType
from kait_os_main.core.common.content import extract_thinking_text
from kait_os_main.core.common.asset_gallery_events import build_gallery_asset_event_payload
from kait_os_main.core.common.markdown_media import build_image_markdown
from kait_os_main.core.common.token_usage import build_provider_tool_context_trace
from kait_os_main.core.llm_direct.runtime_scope import resolve_runtime_scope_value

from kait_os_main.core.runtime import service_ports
from google import genai
from google.genai import types as genai_types
from google.genai.errors import ServerError, ClientError
from google.oauth2 import service_account

from kait_os_main.utils.dict_helpers import deep_merge

from ...base import BaseLLMProvider
from ...message import Message
from ...utils import (
    APIKeyManager,
    ClientPool,
    make_pool_key,
)
from ..common import (
    build_finish_reason_event,
    build_finish_reason_metadata,
    extract_google_finish_reason,
)
from .grounding import build_google_grounding_native_tool_events
from .modules import (
    GoogleProviderConfigToolsMixin,
    GoogleProviderInteractionMixin,
    GoogleProviderPromptMixin,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 🛡️ Universal Monkeypatch for upstream google-genai SDK serialization bug:
# google-genai SDK (v1.51.0+) serializes Pydantic BaseModel parameters (such as
# Schema definitions for tools) using model_dump() without by_alias=True inside
# `_common.py`, `_interactions._compat`, `_interactions._utils._transform`, and `types.py`.
# Additionally, Google Gemini API's Schema specification does NOT support or recognize
# `additionalProperties` (or `additional_properties`) and rejects payloads with a 400 ClientError
# (Unknown name "additionalProperties" or "additional_properties").
# We globally intercept Pydantic BaseModel serialization methods, automatically
# force `by_alias=True`, and recursively strip both keys for all models belonging to `google.genai`.
# ---------------------------------------------------------------------------
def _remove_additional_properties_keys(data):
    """Recursively strip additionalProperties and additional_properties from dicts/lists."""
    if isinstance(data, dict):
        data.pop("additionalProperties", None)
        data.pop("additional_properties", None)
        for k, v in list(data.items()):
            _remove_additional_properties_keys(v)
    elif isinstance(data, list):
        for item in data:
            _remove_additional_properties_keys(item)
    return data

try:
    import pydantic

    # 1. Pydantic v2 (BaseModel.model_dump / model_dump_json) Patch
    if hasattr(pydantic, "BaseModel"):
        orig_model_dump = pydantic.BaseModel.model_dump
        def patched_model_dump(self, *args, **kwargs):
            mod_name = self.__class__.__module__
            if mod_name and ("google.genai" in mod_name):
                if "by_alias" not in kwargs:
                    kwargs["by_alias"] = True
            res = orig_model_dump(self, *args, **kwargs)
            if mod_name and ("google.genai" in mod_name):
                res = _remove_additional_properties_keys(res)
            return res
        pydantic.BaseModel.model_dump = patched_model_dump

        orig_model_dump_json = pydantic.BaseModel.model_dump_json
        def patched_model_dump_json(self, *args, **kwargs):
            mod_name = self.__class__.__module__
            if mod_name and ("google.genai" in mod_name):
                dump_kwargs = kwargs.copy()
                if "by_alias" not in dump_kwargs:
                    dump_kwargs["by_alias"] = True
                dump_kwargs["mode"] = "json"
                res_dict = self.model_dump(*args, **dump_kwargs)
                import json
                return json.dumps(res_dict)
            return orig_model_dump_json(self, *args, **kwargs)
        pydantic.BaseModel.model_dump_json = patched_model_dump_json
        logger.info("[GoogleProvider] Applied universal Pydantic v2 model_dump monkeypatch to strip additionalProperties")
except Exception as pydantic_patch_err:
    logger.warning("[GoogleProvider] Failed to apply universal Pydantic v2 patch: %s", pydantic_patch_err)

try:
    # 2. Pydantic v1 (BaseModel.dict / json) Patch (for compatibility)
    import pydantic.v1 as pydantic_v1
    if hasattr(pydantic_v1, "BaseModel"):
        orig_v1_dict = pydantic_v1.BaseModel.dict
        def patched_v1_dict(self, *args, **kwargs):
            mod_name = self.__class__.__module__
            if mod_name and ("google.genai" in mod_name):
                if "by_alias" not in kwargs:
                    kwargs["by_alias"] = True
            res = orig_v1_dict(self, *args, **kwargs)
            if mod_name and ("google.genai" in mod_name):
                res = _remove_additional_properties_keys(res)
            return res
        pydantic_v1.BaseModel.dict = patched_v1_dict

        orig_v1_json = pydantic_v1.BaseModel.json
        def patched_v1_json(self, *args, **kwargs):
            mod_name = self.__class__.__module__
            if mod_name and ("google.genai" in mod_name):
                dump_kwargs = kwargs.copy()
                if "by_alias" not in dump_kwargs:
                    dump_kwargs["by_alias"] = True
                res_dict = self.dict(*args, **dump_kwargs)
                import json
                return json.dumps(res_dict)
            return orig_v1_json(self, *args, **kwargs)
        pydantic_v1.BaseModel.json = patched_v1_json
        logger.info("[GoogleProvider] Applied universal Pydantic v1 dict/json monkeypatch to strip additionalProperties")
except Exception:
    pass
# --------------------------------------------------------------------------------

RETRY_CONFIG = {
    "max_retries": 3,
    "initial_delay": 1.0,  # seconds
    "max_delay": 8.0,  # seconds
    "exponential_base": 2,
    "jitter": 0.1,  # 10% random jitter to prevent thundering herd
    "retryable_status_codes": {429, 500, 502, 503, 504},  # Server errors + rate limit
    "retryable_exceptions": (ServerError, ClientError),  # google.genai.errors.ServerError/ClientError
}


def _is_retryable_error(error: Exception) -> bool:
    """Check if an error is retryable based on status code or exception type."""
    # Check for google.genai.errors.ServerError or ClientError
    if isinstance(error, RETRY_CONFIG["retryable_exceptions"]):
        # Extract status code if available
        status_code = getattr(error, "status_code", None)
        # 404 is typically misconfiguration/model-path mismatch and should fail fast.
        if status_code == 404:
            return False

        if status_code and status_code in RETRY_CONFIG["retryable_status_codes"]:
            return True

        # 500 INTERNAL without explicit status code
        error_str = str(error).lower()
        if "500" in error_str or "internal" in error_str:
            return True
        if "503" in error_str or "unavailable" in error_str:
            return True
        if "404" in error_str or "not found" in error_str:
            return False

    return False


def _calculate_backoff(attempt: int) -> float:
    """Calculate exponential backoff delay with jitter."""
    return compute_backoff_delay(
        attempt,
        base_delay=RETRY_CONFIG["initial_delay"],
        factor=RETRY_CONFIG["exponential_base"],
        max_delay=RETRY_CONFIG["max_delay"],
        jitter=RETRY_CONFIG["jitter"],
        jitter_mode="upper",
    )


_VERTEX_CREDENTIAL_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)


def _parse_service_account_info(raw_value: Any) -> dict[str, Any]:
    """Return service account info from a dict or JSON string without touching global env."""
    if isinstance(raw_value, dict):
        info = dict(raw_value)
    elif isinstance(raw_value, str):
        raw_text = raw_value.strip()
        if not raw_text:
            raise ValueError("service_account_json is empty")
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError("service_account_json must be a JSON object or JSON string") from exc
        if not isinstance(parsed, dict):
            raise ValueError("service_account_json must decode to a JSON object")
        info = parsed
    else:
        raise TypeError("service_account_json must be a dict or JSON string")

    if info.get("type") != "service_account":
        raise ValueError("service_account_json must have type='service_account'")

    return info


def _service_account_pool_id(info: dict[str, Any]) -> str:
    """Stable, non-secret client-pool identifier for service account material."""
    public_fingerprint_source = {
        "type": info.get("type"),
        "project_id": info.get("project_id"),
        "private_key_id": info.get("private_key_id"),
        "client_email": info.get("client_email"),
        "universe_domain": info.get("universe_domain"),
    }
    digest = hashlib.sha256(
        json.dumps(public_fingerprint_source, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return f"service_account:{digest}"


def _service_account_path_pool_id(path_value: str) -> str:
    resolved = str(Path(path_value).expanduser())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]
    return f"service_account_path:{digest}"


@contextmanager
def _suppress_known_google_sdk_warnings():
    """Suppress non-actionable google-genai warnings for newly added response enums."""
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*is not a valid TrafficType",
            category=UserWarning,
            module=r"google\.genai\._common",
        )
        yield


def _new_google_genai_async_client_args() -> dict[str, Any]:
    """Force google-genai async requests onto httpx instead of implicit aiohttp.

    google-genai prefers aiohttp for async calls when aiohttp is installed and no
    custom async transport is provided. With aiohttp 3.13+, that path emits a
    third-party ClientSession-subclass deprecation warning and can also warn when
    large JSON/upload bodies are sent as raw bytes. Supplying an explicit httpx
    transport keeps the SDK on its httpx async path while preserving normal SDK
    ownership of the AsyncClient lifecycle.
    """
    return {"transport": httpx.AsyncHTTPTransport()}


# ✅ Client Pool (thread-safe, shared utility)
_client_pool: ClientPool[genai.Client] = ClientPool("google")


class GoogleProvider(
    GoogleProviderConfigToolsMixin,
    GoogleProviderPromptMixin,
    GoogleProviderInteractionMixin,
    BaseLLMProvider,
):
    """Google Gemini Provider using the modern google-genai client."""

    # Models that require thought_signature for multi-turn conversations
    THINKING_MODELS = {
        "gemini-3-pro",
        "gemini-3-pro-preview",
        "gemini-3.1-pro",
        "gemini-3.1-pro-preview",
        "gemini-3.1-pro-preview-customtools",
        "gemini-3-pro-image",
        "gemini-3.1-flash-image",
        "gemini-3.1-flash-image-preview",
        "gemini-3-flash",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        "gemini-2.0-flash-thinking",
        "gemini-2.0-flash-thinking-exp",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
        "gemini-3.5-flash",
        # 2026-12 문서 기준 Gemini 4 계열 (manifest 미로드 시 폴백)
        "gemini-4-carbon",
        "gemini-4-argon",
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        # 문서가 thinking을 지원한다고 명시한 현행 이미지 모델
        "gemini-nano-banana-2.1",
        "gemini-3.1-flash-lite-image",
    }
    IMAGE_MODELS = {
        "gemini-3-pro-image",
        "gemini-3.1-flash-image",
        "gemini-3.1-flash-image-preview",
        "gemini-2.5-flash-image",
        # 2026-12 문서 기준 현행 이미지 모델
        "gemini-nano-banana-2.1",
        "gemini-3.1-flash-lite-image",
    }
    # 문서가 thinking_level을 명시한 이미지 모델.
    # 나머지 이미지 모델은 기존처럼 thinking_budget 경로를 유지한다.
    # - gemini-3.1-flash-lite-image: minimal/high (thinking.md 표)
    # - gemini-nano-banana-2.1: minimal/medium/high (모델 페이지, medium 기본)
    THINKING_LEVEL_IMAGE_MODELS = {
        "gemini-nano-banana-2.1",
        "gemini-3.1-flash-lite-image",
    }

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)

        # 중복 thinking 청크 반복 방지용 상태
        self._last_thinking_text: str | None = None
        self._last_thinking_repeat: int = 0
        self._max_thinking_repeats: int = int(os.getenv("GEMINI_MAX_THINKING_REPEATS", "200"))
        self._stream_call_nonce: str | None = None
        self._stream_tool_call_seq: int = 0
        # UTCP tool name normalization map (Gemini function name constraints)
        self._tool_name_map: dict[str, str] = {}
        self._reverse_tool_name_map: dict[str, str] = {}

        # ✅ Config extraction first (to check for Vertex AI)
        base_url, extra_config = self._extract_config()
        use_vertexai = extra_config.get("vertexai", False)
        # google-genai 3.x defaults to v1, where context caching (caches.create) and the
        # Live API are unavailable. Our explicit-caching path calls caches.create, so keep
        # the v1beta default that 1.75.0 used implicitly and pass it to the SDK explicitly.
        api_version = extra_config.get("api_version", "v1beta")
        # Detect whether api_version was explicitly provided
        config_data = self.config or {}
        nested_cfg = config_data.get("config", {}) if isinstance(config_data, dict) else {}
        api_version_explicit = ("api_version" in nested_cfg) or ("api_version" in config_data)

        # Normalize base_url like .../v1beta into base + inferred api_version
        base_url, inferred_version = self._normalize_base_url(base_url)
        if inferred_version:
            if not api_version_explicit:
                api_version = inferred_version
                extra_config["api_version"] = api_version
                logger.debug(
                    "[GoogleProvider] Inferred api_version=%s from base_url, normalized base_url=%s",
                    api_version,
                    base_url,
                )
            elif inferred_version != api_version:
                logger.warning(
                    "[GoogleProvider] base_url implies %s but api_version=%s (explicit). Using explicit api_version.",
                    inferred_version,
                    api_version,
                )

        # If using a custom base_url and api_version is not explicit, default to v1beta for compatibility.
        if base_url and not api_version_explicit and not inferred_version:
            api_version = "v1beta"
            extra_config["api_version"] = api_version
            logger.debug(
                "[GoogleProvider] Defaulted api_version=%s for custom base_url=%s",
                api_version,
                base_url,
            )

        # Local formatter usage
        self.formatter = self._init_formatter("google", model_name=model, api_version=api_version)

        # ✅ API Key Resolution (centralized)
        api_key = APIKeyManager.get_api_key_sync("google", api_key)

        # Runtime endpoint diagnostics (safe to log; no secrets included)
        self._endpoint_diagnostics = {
            "model": self.model,
            "base_url": base_url,
            "api_version": api_version,
            "vertexai": bool(use_vertexai),
            "project_id": bool(extra_config.get("project_id")),
        }

        # ✅ Bearer Token support (OAuth2 for Connected Providers)
        bearer_token = extra_config.get("bearer_token") or extra_config.get("oauth_token")

        # Vertex AI or Bearer Token can run without explicit API key
        if not api_key and not use_vertexai and not bearer_token:
            raise ValueError("Google/Gemini API key is required (unless using Vertex AI or Bearer Token)")

        # Vertex AI Credentials
        service_account_json = extra_config.get("service_account_json")
        service_account_path = extra_config.get("service_account_path")
        project_id = extra_config.get("project_id")
        location = extra_config.get("location")

        # ✅ Auth Context Resolution (Centralized logic from Base)
        auth_ctx = self.get_auth_context()

        # Vertex credential resolution is request/user-scoped.
        # Do not write temp files or mutate GOOGLE_APPLICATION_CREDENTIALS here.
        google_credentials = None
        cred_id = "adc" if use_vertexai else "default"
        if use_vertexai and auth_ctx["type"] != "bearer":
            if service_account_json:
                service_account_info = _parse_service_account_info(service_account_json)
                google_credentials = service_account.Credentials.from_service_account_info(
                    service_account_info,
                    scopes=list(_VERTEX_CREDENTIAL_SCOPES),
                )
                project_id = project_id or service_account_info.get("project_id")
                cred_id = _service_account_pool_id(service_account_info)
            elif service_account_path:
                google_credentials = service_account.Credentials.from_service_account_file(
                    str(service_account_path),
                    scopes=list(_VERTEX_CREDENTIAL_SCOPES),
                )
                project_id = project_id or getattr(google_credentials, "project_id", None)
                cred_id = _service_account_path_pool_id(str(service_account_path))

        credential_mode = cred_id.split(":", 1)[0]
        self._endpoint_diagnostics.update(
            {
                "project_id": bool(project_id),
                "credential_mode": credential_mode,
            }
        )
        logger.debug(
            "[GoogleProvider] base_url=%s vertexai=%s project_configured=%s credential_mode=%s",
            base_url,
            bool(use_vertexai),
            bool(project_id),
            credential_mode,
        )

        # ✅ Client pooling via shared utility
        # pool_key distinguish between Key and Token
        pool_key = make_pool_key(
            auth_ctx["value"] if auth_ctx["type"] == "api_key" else "bearer",
            base_url,
            use_vertexai,
            cred_id,
            project_id,
            location,
            auth_ctx["value"] if auth_ctx["type"] == "bearer" else None
        )

        def create_client():
            # 🌟 [Fix] Vertex AI 모드와 API Key는 상호 배타적임 (Project/location and API key are mutually exclusive)
            # Bearer Token이 있는 경우 headers로 인증을 넘기고 api_key는 None으로 설정하여 충돌 방지
            use_bearer = auth_ctx["type"] == "bearer"

            client_kwargs = {
                "vertexai": use_vertexai
            }

            if use_vertexai:
                # Vertex 모드에서는 API Key를 명시적으로 None으로 설정 (혹은 생략)
                client_kwargs["api_key"] = None
            else:
                client_kwargs["api_key"] = auth_ctx["value"] if not use_bearer else "NOT_REQUIRED"

            headers = {}
            if use_bearer:
                headers["Authorization"] = f"Bearer {auth_ctx['value']}"

            # 🌟 EXTRA: Passthrough headers for identification (internal gateways)
            extra_headers = extra_config.get("extra_headers")
            if extra_headers and isinstance(extra_headers, dict):
                headers.update(extra_headers)
                logger.debug(f"[GoogleProvider] Injected extra headers: {list(extra_headers.keys())}")

            # 🌟 [Fix] Connectored Gateway (Antigravity 등)에서 Quota 관리를 위해 Project ID 헤더 주입
            # Vertex 모드일 때는 SDK가 URL 경로에 프로젝트를 넣으므로 중복 주입하지 않음
            if project_id and not use_vertexai:
                headers["X-Goog-User-Project"] = project_id
                logger.debug(f"[GoogleProvider] Injected header: X-Goog-User-Project={project_id}")

            http_options_kwargs: dict[str, Any] = {
                "async_client_args": _new_google_genai_async_client_args(),
            }
            # Always pass api_version: leaving it unset lets the SDK pick its own default,
            # which moved from v1beta to v1 in google-genai 3.0.0 and would silently break
            # context caching on the default (no base_url, no headers) path.
            http_options_kwargs["api_version"] = api_version
            if base_url or headers:
                http_options_kwargs.update(
                    {
                        "base_url": base_url,
                        "headers": headers if headers else None,
                    }
                )
            client_kwargs["http_options"] = genai_types.HttpOptions(**http_options_kwargs)

            # ... (Vertex AI 로직 생략) ...
            if use_vertexai:
                if google_credentials is not None:
                    client_kwargs["credentials"] = google_credentials
                if project_id: client_kwargs["project"] = project_id
                if location: client_kwargs["location"] = location

            return genai.Client(**client_kwargs)

        self.client = _client_pool.get_or_create(pool_key, create_client)

        # ✅ Gemini Context Caching Manager
        from .cache_manager import GeminiCacheManager
        self.cache_manager = GeminiCacheManager(self.client)

        logger.debug("Google provider initialised with google-genai SDK for model %s", model)

    async def _generate_content_response(self, prompt: Any, final_config: genai_types.GenerateContentConfig):
        last_error: Exception | None = None
        for attempt in range(RETRY_CONFIG["max_retries"] + 1):
            try:
                with _suppress_known_google_sdk_warnings():
                    return await self.client.aio.models.generate_content(
                        model=self.model,
                        contents=prompt,
                        config=final_config,
                    )
            except Exception as e:
                last_error = e

                if not _is_retryable_error(e) or attempt >= RETRY_CONFIG["max_retries"]:
                    logger.error(
                        "[Gemini] Non-retryable error or max retries exceeded: %s | endpoint=%s",
                        e,
                        self._endpoint_diagnostics,
                    )
                    raise

                backoff = _calculate_backoff(attempt)
                logger.warning(
                    f"[Gemini] Retryable error on attempt {attempt + 1}/{RETRY_CONFIG['max_retries'] + 1}: {e}. "
                    f"Retrying in {backoff:.2f}s..."
                )
                await asyncio.sleep(backoff)

        raise last_error or RuntimeError("Unexpected retry loop exit")

    def _is_interaction_model(self) -> bool:
        """Return whether this request should use Google's Interactions API transport."""
        return self._should_use_interactions_api()

    def _is_thinking_model(self) -> bool:
        """
        Check if the current model is a thinking model that requires thought_signature.

        Thinking models like gemini-3-pro-image-preview require thought_signature on ALL parts
        (text, images, function calls) in multi-turn conversations for maintaining context.
        """
        # Manifest에 모델이 존재하면 capability를 SSOT로 사용.
        if self._model_supports is not None:
            return self.supports_capability("thinking")

        model_lower = self.model.lower()
        # Check exact matches and partial matches
        for thinking_model in self.THINKING_MODELS:
            if thinking_model in model_lower:
                return True
        # Also check for "thinking" keyword in model name
        if "thinking" in model_lower:
            return True
        return False

    @staticmethod
    def _serialize_thought_signature(signature_raw: Any) -> str | None:
        """Return a JSON-safe thought signature representation."""
        if not signature_raw:
            return None
        if isinstance(signature_raw, (bytes, bytearray, memoryview)):
            return base64.b64encode(bytes(signature_raw)).decode("utf-8")
        if isinstance(signature_raw, str):
            return signature_raw
        return None

    # supports_structured_output()는 BaseLLMProvider에서 manifest 기반으로 자동 판단

    @staticmethod
    def _validate_non_empty_prompt(prompt: Any) -> None:
        if prompt:
            return
        raise ValueError("Google provider requires non-empty prompt contents")

    @staticmethod
    def _tool_context_trace_has_applied_payload(trace: dict[str, Any] | None) -> bool:
        return isinstance(trace, dict) and bool(trace.get("applied"))

    def _build_google_tool_context_trace(
        self,
        final_config: genai_types.GenerateContentConfig,
        *,
        conversion_path: str,
    ) -> dict[str, Any]:
        return build_provider_tool_context_trace(
            provider="google",
            provider_variant="google_generate_content",
            model_name=self.model,
            request_field="config.tools",
            tools_payload=getattr(final_config, "tools", None),
            request_payload_path=("config", "tools"),
            conversion_path=conversion_path,
        )

    @staticmethod
    def _is_substantive_stream_event(event: Any) -> bool:
        if not isinstance(event, dict):
            return True

        event_type = str(event.get("type") or "").strip().lower()
        if event_type in {"usage_metadata", "response_metadata"}:
            return False
        if event_type in {"content", "thinking"}:
            return bool(event.get("content"))
        return True

    @staticmethod
    def _estimate_base64_payload_bytes(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray, memoryview)):
            return len(bytes(value))
        if not isinstance(value, str):
            return None

        payload = value.strip()
        if not payload:
            return 0
        if payload.startswith("data:"):
            _, _, payload = payload.partition(",")
        compact = "".join(payload.split())
        if not compact:
            return 0
        padding = len(compact) - len(compact.rstrip("="))
        return max(0, (len(compact) * 3 // 4) - padding)

    @staticmethod
    def _increment_count(mapping: dict[str, int], key: Any) -> None:
        normalized = str(key or "unknown").strip() or "unknown"
        mapping[normalized] = mapping.get(normalized, 0) + 1

    @classmethod
    def _build_stream_prompt_diagnostics(cls, prompt: Any) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "prompt_type": type(prompt).__name__,
            "item_count": 0,
            "role_counts": {},
            "part_count": 0,
            "text_chars": 0,
            "unsafe_control_chars": 0,
            "inline_data_parts": 0,
            "inline_data_estimated_bytes": 0,
            "inline_data_mime_counts": {},
            "file_data_parts": 0,
            "file_data_mime_counts": {},
            "file_uri_count": 0,
            "function_response_inline_data_parts": 0,
        }

        if not isinstance(prompt, list):
            return summary

        summary["item_count"] = len(prompt)
        role_counts: dict[str, int] = {}
        inline_mime_counts: dict[str, int] = {}
        file_mime_counts: dict[str, int] = {}
        total_parts = 0
        total_text_chars = 0
        unsafe_control_chars = 0
        inline_parts = 0
        inline_estimated_bytes = 0
        file_parts = 0
        file_uri_count = 0
        function_response_inline_parts = 0

        def _field(source: Any, key: str, default: Any = None) -> Any:
            if isinstance(source, dict):
                return source.get(key, default)
            return getattr(source, key, default)

        def _diagnose_inline_data(inline_data: Any) -> None:
            nonlocal inline_parts, inline_estimated_bytes
            if not inline_data:
                return
            inline_parts += 1
            mime_type = _field(inline_data, "mime_type") or _field(inline_data, "mimeType")
            cls._increment_count(inline_mime_counts, mime_type)
            estimated = cls._estimate_base64_payload_bytes(_field(inline_data, "data"))
            if estimated is not None:
                inline_estimated_bytes += estimated

        def _diagnose_file_data(file_data: Any) -> None:
            nonlocal file_parts, file_uri_count
            if not file_data:
                return
            file_parts += 1
            mime_type = _field(file_data, "mime_type") or _field(file_data, "mimeType")
            cls._increment_count(file_mime_counts, mime_type)
            file_uri = _field(file_data, "file_uri") or _field(file_data, "fileUri") or _field(file_data, "uri")
            if isinstance(file_uri, str) and file_uri.strip():
                file_uri_count += 1

        def _diagnose_function_response(function_response: Any) -> None:
            nonlocal function_response_inline_parts
            if not function_response:
                return
            response_parts = _field(function_response, "parts")
            if not isinstance(response_parts, list):
                return
            for response_part in response_parts:
                inline_data = _field(response_part, "inline_data") or _field(response_part, "inlineData")
                if inline_data:
                    function_response_inline_parts += 1
                    _diagnose_inline_data(inline_data)

        for item in prompt:
            role = _field(item, "role")
            parts = _field(item, "parts")

            role_key = str(role or "unknown")
            role_counts[role_key] = role_counts.get(role_key, 0) + 1

            if not isinstance(parts, list):
                continue

            total_parts += len(parts)
            for part in parts:
                text = _field(part, "text")
                if isinstance(text, str):
                    total_text_chars += len(text)
                    unsafe_control_chars += sum(1 for char in text if ord(char) < 32 and char not in "\r\n\t")

                _diagnose_inline_data(_field(part, "inline_data") or _field(part, "inlineData"))
                _diagnose_file_data(_field(part, "file_data") or _field(part, "fileData"))
                _diagnose_function_response(
                    _field(part, "function_response") or _field(part, "functionResponse")
                )

        summary["role_counts"] = role_counts
        summary["part_count"] = total_parts
        summary["text_chars"] = total_text_chars
        summary["unsafe_control_chars"] = unsafe_control_chars
        summary["inline_data_parts"] = inline_parts
        summary["inline_data_estimated_bytes"] = inline_estimated_bytes
        summary["inline_data_mime_counts"] = inline_mime_counts
        summary["file_data_parts"] = file_parts
        summary["file_data_mime_counts"] = file_mime_counts
        summary["file_uri_count"] = file_uri_count
        summary["function_response_inline_data_parts"] = function_response_inline_parts
        return summary

    async def ainvoke(self, messages: list[Message]) -> Message:
        """Non-streaming invocation using async client."""
        # ✅ Interactions API 전용 모델인 경우 별도 처리
        if self._is_interaction_model():
            return await self._ainvoke_interaction(messages)

        # ✅ Use _build_prompt to separate system instruction (better for caching and modern API)
        prompt, system_instruction = self._build_prompt(messages)
        cache_file_refs = self._extract_cacheable_file_refs_from_messages(messages)

        # ✅ Context Caching (Explicit Opt-in)
        cached_content_name = None
        if self.config.get("use_explicit_caching") and (system_instruction or cache_file_refs):
            original_prompt = prompt
            original_system_instruction = system_instruction
            cached_content_name = await self.cache_manager.get_or_create_cache(
                model=self.model,
                system_instruction=system_instruction,
                ttl=self.config.get("cache_ttl", "3600s"),
                file_refs=cache_file_refs,
            )
            if cached_content_name:
                candidate_prompt = self._strip_file_parts_from_prompt(prompt) if cache_file_refs else prompt
                if candidate_prompt:
                    prompt = candidate_prompt
                    system_instruction = None
                else:
                    logger.info(
                        "[Gemini] Skipping cached_content attachment because removing cached prefix would empty the prompt"
                    )
                    prompt = original_prompt
                    system_instruction = original_system_instruction
                    cached_content_name = None

        self._validate_non_empty_prompt(prompt)
        final_config = self._build_generate_config(cached_content_name=cached_content_name)

        # Add system_instruction to config if present
        if system_instruction:
            config_dict = {field: getattr(final_config, field) for field in final_config.model_fields_set}
            config_dict["system_instruction"] = system_instruction
            final_config = self._instantiate_generate_content_config(config_dict)

        tool_context_trace = self._build_google_tool_context_trace(
            final_config,
            conversion_path="google.models.generate_content.config",
        )
        response = await self._generate_content_response(prompt, final_config)

        content_text, tool_calls, reasoning_text, response_metadata = await self._extract_response_content(response)
        metadata: dict[str, Any] = {}
        if response_metadata:
            metadata.update(response_metadata)
        if self._tool_context_trace_has_applied_payload(tool_context_trace):
            metadata["tool_context_trace"] = tool_context_trace

        return Message.assistant(
            content_text,
            tool_calls=tool_calls or None,
            metadata=metadata or None,
        )

    async def astream(self, messages: list[Message]) -> AsyncGenerator:
        """Streaming invocation using the new SDK."""
        logger.debug("[Gemini] astream called with %d messages", len(messages))
        # 스트림 단위 tool_call ID 안정화를 위한 nonce
        self._stream_call_nonce = uuid4().hex[:10]
        self._stream_tool_call_seq = 0

        # ✅ Interactions API 전용 모델인 경우 별도 처리
        if self._is_interaction_model():
            try:
                async for event in self._astream_interaction(messages):
                    yield event
            finally:
                self._stream_call_nonce = None
                self._stream_tool_call_seq = 0
            return

        # 🛡️ SDK 1.51.0+: generate_content_stream()도 system_instruction 지원
        prompt, system_instruction = self._build_prompt(messages)
        cache_file_refs = self._extract_cacheable_file_refs_from_messages(messages)

        # 🛡️ DEFENSIVE FIX: Skip heartbeat lines manually if we are using a custom base_url/gateway
        # and standard SDK streaming can't handle non-JSON lines.
        # However, the SDK `stream` object is an async iterator of objects.
        # The JSON error happens INSIDE the SDK during chunk decoding.

        # ⚡ Explicit Caching (Gemini API)
        cached_content_name = None
        if self.config.get("use_explicit_caching") and (system_instruction or cache_file_refs):
            original_prompt = prompt
            original_system_instruction = system_instruction
            ttl = self.config.get("cache_ttl", "3600s")

            cached_content_name = await self.cache_manager.get_or_create_cache(
                model=self.model,
                system_instruction=system_instruction,
                ttl=ttl,
                file_refs=cache_file_refs,
            )

            if cached_content_name:
                candidate_prompt = self._strip_file_parts_from_prompt(prompt) if cache_file_refs else prompt
                if candidate_prompt:
                    prompt = candidate_prompt
                    system_instruction = None
                else:
                    logger.info(
                        "[Gemini] Skipping cached_content attachment because removing cached prefix would empty the prompt"
                    )
                    prompt = original_prompt
                    system_instruction = original_system_instruction
                    cached_content_name = None

        self._validate_non_empty_prompt(prompt)
        final_config = self._build_generate_config(cached_content_name=cached_content_name)

        # ✅ system_instruction을 config에 추가 (SDK 1.51.0+)
        if system_instruction:
            # GenerateContentConfig는 immutable이므로 재생성 필요
            config_dict = {}

            for field in [
                "generation_config",
                "thinking_config",
                "tools",
                "tool_config",
                "automatic_function_calling",
                "media_resolution",
                "response_json_schema",
                "response_schema",
                "response_mime_type",
            ]:
                value = getattr(final_config, field, None)
                if value is not None:
                    config_dict[field] = value

            config_dict["system_instruction"] = system_instruction

            final_config = self._instantiate_generate_content_config(config_dict)
            logger.debug("[Gemini] Added system_instruction to streaming config")
            logger.info(f"[Gemini] Final config fields: {list(config_dict.keys())}")

        tool_context_trace = self._build_google_tool_context_trace(
            final_config,
            conversion_path="google.models.generate_content_stream.config",
        )

        last_error: Exception | None = None
        retry_provenance: list[dict[str, Any]] = []
        tool_context_trace_event_emitted = False
        try:
            for attempt in range(RETRY_CONFIG["max_retries"] + 1):
                self._last_thinking_text = None
                self._last_thinking_repeat = 0

                emitted = False
                substantive_chunks = 0
                non_substantive_events: list[dict[str, Any]] = []
                visible_started = False
                terminal_observed = False

                # 🔍 Debugging: Log model name to catch "Provider Mismatch" (e.g. using 'qwen' with Google)
                if attempt == 0:
                    logger.info(f"[Gemini] Starting stream with model: '{self.model}'")
                    model_lower = self.model.lower()
                    if "gemini" not in model_lower and not model_lower.startswith(("models/", "tunedmodels/")):
                        logger.warning(
                            f"[Gemini] ⚠️ Suspicious model name '{self.model}' for Google Provider. "
                            "If this is not a Gemini model, 404 Not Found errors are expected."
                        )

                try:
                    # Use async stream directly. Buffer usage/metadata-only events until the first
                    # substantive payload so transient empty streams can be retried without leaking
                    # duplicate usage events into the user-visible stream.
                    async for event in self._stream_once(prompt, final_config):
                        emitted = True
                        if (
                            isinstance(event, dict)
                            and event.get("type") == "response_metadata"
                            and event.get("finish_reason")
                        ):
                            terminal_observed = True
                        if self._is_substantive_stream_event(event):
                            substantive_chunks += 1
                            if not visible_started:
                                visible_started = True
                                if (
                                    not tool_context_trace_event_emitted
                                    and self._tool_context_trace_has_applied_payload(tool_context_trace)
                                ):
                                    yield {"type": "response_metadata", "tool_context_trace": tool_context_trace}
                                    tool_context_trace_event_emitted = True
                                for buffered_event in non_substantive_events:
                                    yield buffered_event
                                non_substantive_events.clear()
                            yield event
                            continue

                        if visible_started:
                            yield event
                        elif isinstance(event, dict):
                            non_substantive_events.append(event)

                    if terminal_observed:
                        for buffered_event in non_substantive_events:
                            yield buffered_event
                        return

                    if substantive_chunks > 0:
                        yield {
                            "type": "stream_error",
                            "error": "Gemini stream closed before a terminal finish event",
                            "partial_output_preserved": True,
                            "chunks_received": substantive_chunks,
                            "emitted_payload_count": substantive_chunks,
                            "response_status": "incomplete",
                            "stream_cutoff_kind": "provider_stream_ended_before_terminal",
                            "attempt": attempt + 1,
                            "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                        }
                        return

                    disconnect_diagnostic = {
                        "stream_nonce": self._stream_call_nonce,
                        "attempt": attempt + 1,
                        "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                        "emitted": emitted,
                        "substantive_chunks": substantive_chunks,
                        "non_substantive_event_count": len(non_substantive_events),
                        "prompt": self._build_stream_prompt_diagnostics(prompt),
                        "endpoint": self._endpoint_diagnostics,
                    }
                    retry_provenance.append(
                        {
                            "stage": "provider_empty_stream_no_substantive_event",
                            "attempt": attempt + 1,
                            "emitted": emitted,
                            "substantive_chunks": substantive_chunks,
                            "non_substantive_event_count": len(non_substantive_events),
                        }
                    )
                    if attempt < RETRY_CONFIG["max_retries"]:
                        backoff = _calculate_backoff(attempt)
                        logger.warning(
                            "[Gemini] Stream completed without substantive events; retrying: diagnostic=%s backoff_seconds=%.2f",
                            disconnect_diagnostic,
                            backoff,
                        )
                        await asyncio.sleep(backoff)
                        continue

                    logger.error(
                        "[Gemini] Stream completed without substantive events after retries: diagnostic=%s",
                        disconnect_diagnostic,
                    )
                    for buffered_event in non_substantive_events:
                        yield buffered_event
                    stream_error_event = {
                        "type": "stream_error",
                        "error": "Gemini stream closed before completion",
                        "partial_output_preserved": False,
                        "chunks_received": substantive_chunks,
                        "attempt": attempt + 1,
                        "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                        "retry_provenance": retry_provenance,
                        "prompt_diagnostics": disconnect_diagnostic["prompt"],
                    }
                    if self._tool_context_trace_has_applied_payload(tool_context_trace):
                        stream_error_event["tool_context_trace"] = tool_context_trace
                    yield stream_error_event
                    return
                except Exception as e:
                    last_error = e
                    retryable_error = _is_retryable_error(e)

                    if terminal_observed:
                        for buffered_event in non_substantive_events:
                            yield buffered_event
                        return

                    if substantive_chunks > 0:
                        retry_provenance.append(
                            {
                                "stage": "provider_stream_error_after_payload",
                                "attempt": attempt + 1,
                                "exception_type": type(e).__name__,
                                "exception": str(e),
                                "retryable": retryable_error,
                                "substantive_chunks": substantive_chunks,
                            }
                        )
                        yield {
                            "type": "stream_error",
                            "error": str(e),
                            "partial_output_preserved": True,
                            "chunks_received": substantive_chunks,
                            "emitted_payload_count": substantive_chunks,
                            "response_status": "incomplete",
                            "stream_cutoff_kind": "provider_stream_error_after_payload",
                            "attempt": attempt + 1,
                            "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                            "retry_provenance": retry_provenance,
                        }
                        return

                    if retryable_error and attempt < RETRY_CONFIG["max_retries"]:
                        backoff = _calculate_backoff(attempt)
                        retry_diagnostic = {
                            "stream_nonce": self._stream_call_nonce,
                            "attempt": attempt + 1,
                            "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                            "emitted": emitted,
                            "substantive_chunks": substantive_chunks,
                            "exception_type": type(e).__name__,
                            "exception": str(e),
                            "retryable": True,
                            "backoff_seconds": round(backoff, 3),
                            "prompt": self._build_stream_prompt_diagnostics(prompt),
                            "endpoint": self._endpoint_diagnostics,
                        }
                        logger.warning(
                            "[Gemini] Retryable stream error; scheduling retry: diagnostic=%s",
                            retry_diagnostic,
                        )
                        await asyncio.sleep(backoff)
                        continue

                    failure_diagnostic = {
                        "stream_nonce": self._stream_call_nonce,
                        "attempt": attempt + 1,
                        "max_attempts": RETRY_CONFIG["max_retries"] + 1,
                        "emitted": emitted,
                        "substantive_chunks": substantive_chunks,
                        "exception_type": type(e).__name__,
                        "exception": str(e),
                        "retryable": retryable_error,
                        "prompt": self._build_stream_prompt_diagnostics(prompt),
                        "endpoint": self._endpoint_diagnostics,
                    }
                    logger.error(
                        "[Gemini] Stream error after emission boundary: diagnostic=%s",
                        failure_diagnostic,
                    )
                    raise

            raise last_error or RuntimeError("Unexpected stream retry loop exit")
        finally:
            self._stream_call_nonce = None
            self._stream_tool_call_seq = 0

    async def _stream_once(
        self,
        prompt: Any,
        final_config: genai_types.GenerateContentConfig,
        *,
        tool_context_trace: dict[str, Any] | None = None,
    ) -> AsyncGenerator:
        """Internal helper to stream from the async client once."""
        _ = tool_context_trace
        with _suppress_known_google_sdk_warnings():
            stream = await self.client.aio.models.generate_content_stream(
                model=self.model,
                contents=prompt,
                config=final_config,
            )

            last_content = None
            grounding_metadata_emitted = False
            grounding_call_emitted = False
            grounding_result_emitted = False
            emitted_tool_call_ids: set[str] = set()
            emitted_tool_call_signatures: set[str] = set()

            async for item in stream:
                # 🆕 Usage Metadata Handling (w/ Caching Info)
                usage_data = self._extract_usage_payload(getattr(item, "usage_metadata", None))
                if usage_data is not None:
                    cached_tokens = usage_data["cached_tokens"]

                    # Only log specifically if cache hit occurs to avoid spam
                    if cached_tokens > 0:
                        logger.debug(f"[Gemini Stream] 💰 Implicit Cache Hit: {cached_tokens} tokens")

                    yield {"type": "usage_metadata", "usage": usage_data}

                for event in await self._convert_stream_chunk(item):
                    event_type = event.get("type")
                    if event_type == SegmentType.CONTENT:
                        content_text = event.get("content")
                        if content_text == last_content:
                            logger.debug("[Gemini] Skipping duplicate content chunk")
                            continue
                        last_content = content_text
                    elif event_type == SegmentType.TOOL_CALL:
                        tool_call_id = str(event.get("id") or "")
                        if tool_call_id and tool_call_id in emitted_tool_call_ids:
                            logger.debug("[Gemini] Skipping duplicate tool_call id=%s", tool_call_id)
                            continue

                        signature = None
                        if not tool_call_id:
                            try:
                                signature = f"{event.get('name')}::{json.dumps(event.get('args') or {}, sort_keys=True, ensure_ascii=False)}"
                            except Exception:
                                signature = f"{event.get('name')}::{event.get('args')}"
                            if signature in emitted_tool_call_signatures:
                                logger.debug("[Gemini] Skipping duplicate tool_call signature")
                                continue

                        if tool_call_id:
                            emitted_tool_call_ids.add(tool_call_id)
                        elif signature:
                            emitted_tool_call_signatures.add(signature)
                    elif event_type == "grounding_metadata":
                        if grounding_metadata_emitted:
                            logger.debug("[Gemini] Skipping duplicate grounding_metadata")
                            continue
                        grounding_metadata_emitted = True
                    elif event.get("tool_name") in {"google_search", "google_maps"}:
                        if event_type == SegmentType.NATIVE_TOOL_CALL:
                            if grounding_call_emitted:
                                logger.debug("[Gemini] Skipping duplicate grounding native_tool_call")
                                continue
                            grounding_call_emitted = True
                        elif event_type == SegmentType.NATIVE_TOOL_RESULT:
                            if grounding_result_emitted:
                                logger.debug("[Gemini] Skipping duplicate grounding native_tool_result")
                                continue
                            grounding_result_emitted = True

                    yield event

                finish_event = build_finish_reason_event(extract_google_finish_reason(item))
                if finish_event is not None:
                    yield finish_event

    async def _astream_via_non_streaming(
        self,
        prompt: Any,
        final_config: genai_types.GenerateContentConfig,
        *,
        emitted_text: str = "",
        skip_images: bool = False,
    ) -> AsyncGenerator:
        tool_context_trace = self._build_google_tool_context_trace(
            final_config,
            conversion_path="google.models.generate_content.config.stream_fallback",
        )
        response = await self._generate_content_response(prompt, final_config)
        image_event_count = 0

        if self._tool_context_trace_has_applied_payload(tool_context_trace):
            yield {"type": "response_metadata", "tool_context_trace": tool_context_trace}

        usage_data = self._extract_usage_payload(getattr(response, "usage_metadata", None))
        if usage_data is not None:
            cached_tokens = usage_data["cached_tokens"]
            if cached_tokens > 0:
                logger.debug(f"[Gemini Stream] 💰 Implicit Cache Hit: {cached_tokens} tokens")
            yield {"type": "usage_metadata", "usage": usage_data}

        for event in await self._convert_stream_chunk(response, skip_inline_images=False):
            if not isinstance(event, dict):
                yield event
                continue

            event_type = event.get("type")
            if skip_images and event_type == SegmentType.IMAGE_GENERATION:
                continue
            if event_type == SegmentType.IMAGE_GENERATION:
                image_event_count += 1

            if event_type == SegmentType.CONTENT and emitted_text:
                content_text = event.get("content")
                if isinstance(content_text, str):
                    if content_text.startswith(emitted_text):
                        content_text = content_text[len(emitted_text) :]
                    else:
                        idx = content_text.find(emitted_text)
                        if idx != -1:
                            content_text = content_text[idx + len(emitted_text) :]
                    if not content_text:
                        continue
                    event = {**event, "content": content_text}

            yield event

        logger.info("[Gemini] Non-stream fallback emitted image_generation events: %s", image_event_count)

    async def _stream_from_ainvoke(self, messages: list[Message]) -> AsyncGenerator:
        response = await self.ainvoke(messages)

        reasoning_text = extract_thinking_text(response.content)
        if reasoning_text:
            provider_name = "google"
            if isinstance(response.content, list):
                provider_name = next(
                    (
                        part.get("provider")
                        for part in response.content
                        if isinstance(part, dict)
                        and str(part.get("type") or "").strip().lower() == "thinking"
                        and isinstance(part.get("provider"), str)
                        and part.get("provider").strip()
                    ),
                    "google",
                )
            yield {"type": SegmentType.THINKING, "provider": provider_name, "content": reasoning_text}

        content_text = ""
        if response.content:
            try:
                content_text = "".join(
                    part.get("text", "")
                    for part in response.content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            except Exception:
                content_text = ""
        if content_text:
            yield {"type": SegmentType.CONTENT, "content": content_text}

        for call in response.tool_calls or []:
            event = {
                "type": SegmentType.TOOL_CALL,
                "id": call["id"],
                "name": call["name"],
                "args": call["args"],
            }
            if call.get("original_name"):
                event["original_name"] = call["original_name"]
            yield event

    def bind_tools(self, tools: list[dict[str, Any]]):
        self.config["tools"] = tools
        return self

    def _coerce_response_payload_dict(self, payload: Any) -> dict[str, Any] | None:
        """Serialize SDK payload without touching convenience accessors like `.text`."""
        if payload is None:
            return None
        if isinstance(payload, dict):
            return payload

        for attr in ("model_dump", "to_dict"):
            handler = getattr(payload, attr, None)
            if callable(handler):
                try:
                    dumped = handler()
                except Exception:
                    continue
                if isinstance(dumped, dict):
                    return dumped

        for attr in ("model_dump_json", "to_json"):
            handler = getattr(payload, attr, None)
            if callable(handler):
                try:
                    payload_json = handler()
                except Exception:
                    continue
                if isinstance(payload_json, str):
                    try:
                        parsed = json.loads(payload_json)
                    except Exception:
                        continue
                    if isinstance(parsed, dict):
                        return parsed

        return None

    def _extract_text_from_payload_dict(self, payload: Any) -> str | None:
        """Extract text strictly from `candidates[].content.parts`/`parts` fields."""
        payload_dict = self._coerce_response_payload_dict(payload)
        if not payload_dict:
            return None

        texts: list[str] = []

        def _collect(parts: Any) -> None:
            if not isinstance(parts, list):
                return
            for part in parts:
                if not isinstance(part, dict):
                    continue
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)

        candidates = payload_dict.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                content = candidate.get("content")
                if isinstance(content, dict):
                    _collect(content.get("parts"))

        if not texts:
            _collect(payload_dict.get("parts"))

        joined = "\n".join(text for text in texts if text).strip()
        return joined or None

    @staticmethod
    def _extract_usage_payload(usage_metadata: Any) -> dict[str, Any] | None:
        if usage_metadata is None:
            return None

        def _first_int(*names: str) -> int:
            for name in names:
                if isinstance(usage_metadata, dict):
                    raw_value = usage_metadata.get(name)
                else:
                    raw_value = getattr(usage_metadata, name, None)
                if raw_value is None:
                    continue
                try:
                    return max(0, int(raw_value))
                except (TypeError, ValueError):
                    continue
            return 0

        prompt_tokens = _first_int("prompt_token_count", "prompt_tokens")
        completion_tokens = _first_int("candidates_token_count", "completion_tokens")
        total_tokens = _first_int("total_token_count", "total_tokens")
        cached_tokens = _first_int("cached_content_token_count", "cached_tokens")
        thoughts_tokens = _first_int("thoughts_token_count", "thoughts_tokens")
        tool_use_prompt_tokens = _first_int("tool_use_prompt_token_count", "tool_use_prompt_tokens")

        if (
            prompt_tokens <= 0
            and completion_tokens <= 0
            and total_tokens <= 0
            and cached_tokens <= 0
            and thoughts_tokens <= 0
            and tool_use_prompt_tokens <= 0
        ):
            return None

        payload: dict[str, Any] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
            "thoughts_tokens": thoughts_tokens,
        }
        if tool_use_prompt_tokens > 0:
            payload["tool_use_prompt_tokens"] = tool_use_prompt_tokens
        return payload

    def _extract_usage_metadata_details(self, usage_metadata: Any) -> dict[str, Any] | None:
        if usage_metadata is None:
            return None

        details: dict[str, Any] = {}
        prompt_tokens_details = self._serialize_google_payload(
            self._get_attr_or_item(usage_metadata, "prompt_tokens_details")
        )
        if isinstance(prompt_tokens_details, list) and prompt_tokens_details:
            details["prompt_tokens_details"] = prompt_tokens_details

        tool_use_prompt_tokens_details = self._serialize_google_payload(
            self._get_attr_or_item(usage_metadata, "tool_use_prompt_tokens_details")
        )
        if isinstance(tool_use_prompt_tokens_details, list) and tool_use_prompt_tokens_details:
            details["tool_use_prompt_tokens_details"] = tool_use_prompt_tokens_details

        return details or None

    async def _convert_stream_chunk(
        self, chunk: Any, *, skip_inline_images: bool = False
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        content_parts: list[dict[str, Any]] = []
        grounding_metadata = self._extract_grounding_metadata_payload(chunk)
        if grounding_metadata:
            events.append({"type": "grounding_metadata", "data": grounding_metadata})
            events.extend(build_google_grounding_native_tool_events(grounding_metadata))

        url_context_metadata = self._extract_url_context_metadata_payload(chunk)
        if url_context_metadata:
            events.append(
                {
                    "type": "response_metadata",
                    "url_context_metadata": url_context_metadata,
                }
            )

        usage_details = self._extract_usage_metadata_details(self._get_attr_or_item(chunk, "usage_metadata"))
        if usage_details:
            events.append(
                {
                    "type": "response_metadata",
                    "usage_details": usage_details,
                }
            )

        parsed_any_part = False
        for candidate in getattr(chunk, "candidates", []) or []:
            content = getattr(candidate, "content", None)
            if not content:
                continue
            for part in getattr(content, "parts", []) or []:
                parsed_any_part = True
                await self._parse_part(
                    part,
                    content_parts,
                    tool_calls,
                    events,
                    skip_inline_images=skip_inline_images,
                )

        # SDK 별 응답 차이 대응:
        # 일부 응답은 candidates 없이 top-level response.parts만 채워질 수 있음
        if not parsed_any_part:
            for part in getattr(chunk, "parts", []) or []:
                parsed_any_part = True
                await self._parse_part(
                    part,
                    content_parts,
                    tool_calls,
                    events,
                    skip_inline_images=skip_inline_images,
                )

        # Some SDK payloads may be dict-like without rich typed parts.
        # Fallback stays parts-based to avoid `.text` accessor warnings on non-text parts.
        if not events:
            fallback_text = self._extract_text_from_payload_dict(chunk)
            if fallback_text:
                events.append({"type": SegmentType.CONTENT, "content": fallback_text})

        return events

    async def _extract_response_content(
        self, response: Any, *, skip_inline_images: bool = False
    ) -> tuple[str | list[dict[str, Any]], list[dict[str, Any]], str | None, dict[str, Any] | None]:
        content_parts: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []

        final_grounding_metadata = self._extract_grounding_metadata_payload(response) or {}
        final_url_context_metadata = self._extract_url_context_metadata_payload(response) or {}
        usage_details = self._extract_usage_metadata_details(getattr(response, "usage_metadata", None))

        parsed_any_part = False
        if getattr(response, "candidates", None):
            for candidate in response.candidates:
                content = getattr(candidate, "content", None)
                if not content:
                    continue
                for part in getattr(content, "parts", []) or []:
                    parsed_any_part = True
                    await self._parse_part(
                        part,
                        content_parts,
                        tool_calls,
                        skip_inline_images=skip_inline_images,
                    )

        # SDK 별 응답 차이 대응:
        # 일부 non-stream 응답은 top-level response.parts만 제공
        if not parsed_any_part:
            for part in getattr(response, "parts", []) or []:
                parsed_any_part = True
                await self._parse_part(
                    part,
                    content_parts,
                    tool_calls,
                    skip_inline_images=skip_inline_images,
                )

        if not content_parts:
            fallback_text = self._extract_text_from_payload_dict(response)
            if fallback_text:
                content_parts.append({"type": "text", "text": fallback_text})

        has_structured_parts = any(
            str(part.get("type") or "").strip().lower() != ContentPartType.TEXT.value or part.get("thought_signature")
            for part in content_parts
            if isinstance(part, dict)
        )
        if has_structured_parts:
            content_val: str | list[dict[str, Any]] = content_parts
        else:
            content_val = "".join(
                str(part.get("text") or "")
                for part in content_parts
                if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == ContentPartType.TEXT.value
            ).strip()

        reasoning_text = "\n".join(
            str(part.get("text") or part.get("thinking") or "").strip()
            for part in content_parts
            if isinstance(part, dict)
            and str(part.get("type") or "").strip().lower() == "thinking"
            and str(part.get("text") or part.get("thinking") or "").strip()
        ).strip() or None

        # Merge reasoning metadata with grounding metadata
        final_metadata: dict[str, Any] = {}
        if final_grounding_metadata:
            final_metadata["grounding_metadata"] = final_grounding_metadata
            final_metadata["response_events"] = [
                {"type": "grounding_metadata", "data": final_grounding_metadata}
            ]
            final_metadata["native_tools"] = build_google_grounding_native_tool_events(final_grounding_metadata)
        if final_url_context_metadata:
            final_metadata["url_context_metadata"] = final_url_context_metadata
        if usage_details:
            final_metadata["usage_details"] = usage_details

        finish_metadata = build_finish_reason_metadata(extract_google_finish_reason(response))
        if finish_metadata:
            final_metadata.update(finish_metadata)

        # ✅ Usage Logging
        usage_data = self._extract_usage_payload(getattr(response, "usage_metadata", None))
        if usage_data is not None:
            final_metadata["usage"] = usage_data

            prompt_token_count = usage_data["prompt_tokens"]
            candidates_token_count = usage_data["completion_tokens"]
            cached_count = usage_data["cached_tokens"]

            if cached_count > 0:
                # prompt_token_count includes cached_count, so calculate actual new tokens
                new_tokens = prompt_token_count - cached_count
                logger.info(
                    f"[Gemini Usage] 💰 CACHE HIT! "
                    f"New Input: {new_tokens}, Cached: {cached_count} (Total Input: {prompt_token_count}), "
                    f"Output: {candidates_token_count}"
                )
            else:
                logger.debug(f"[Gemini Usage] Input: {prompt_token_count}, Output: {candidates_token_count}")

        return content_val, tool_calls, reasoning_text, final_metadata if final_metadata else None

    async def _parse_part(
        self,
        part: Any,
        content_parts: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        events: list[dict[str, Any]] | None = None,
        *,
        skip_inline_images: bool = False,
    ) -> None:
        text = getattr(part, "text", None)
        is_thought = getattr(part, "thought", False)
        function_call_preview = getattr(part, "function_call", None)
        inline_data_preview = getattr(part, "inline_data", None)
        has_structured_payload = any(
            candidate is not None
            for candidate in (
                function_call_preview,
                inline_data_preview,
                getattr(part, "executable_code", None),
                getattr(part, "code_execution_result", None),
                getattr(part, "function_response", None),
                getattr(part, "file_data", None),
            )
        )

        # 🔍 디버깅: Part 도착 순서 로깅
        # 🔇 DEBUG 레벨로 변경 (도배 방지 - 매 파트마다 호출)
        logger.debug(
            f"[Gemini _parse_part] Part received - "
            f"has_text: {bool(text)}, "
            f"has_function_call: {bool(function_call_preview)}, "
            f"text_preview: {text[:50] if text else 'None'}"
        )

        if not is_thought:
            part_type = getattr(part, "type", None) or getattr(part, "type_", None)
            if isinstance(part_type, str) and part_type.lower() in {"thought", "thinking"}:
                is_thought = True

        if not is_thought:
            role = getattr(part, "role", None)
            if isinstance(role, str) and role.lower() in {"thought", "thinking"}:
                is_thought = True

        if not is_thought:
            metadata = getattr(part, "metadata", None) or {}
            if isinstance(metadata, dict):
                thought_flag = metadata.get("thought") or metadata.get("is_thought")
                if thought_flag:
                    is_thought = True

        # 🚨 CRITICAL: Check for thought_signature even on parts with empty text
        # Per Gemini docs: "During a model response not containing a FC with a streaming request,
        # the model may return the thought signature in a part with an empty text content part."
        thought_signature_raw = getattr(part, "thought_signature", None)
        thought_signature = self._serialize_thought_signature(thought_signature_raw)
        if thought_signature:
            # 🔇 INFO로 변경 (signature는 중요한 정보이미로 DEBUG는 너무 낮음)
            logger.info(
                f"[GEMINI SIGNATURE] Found thought_signature on part (is_thought={is_thought}, has_text={bool(text)})"
            )

        if text:
            if is_thought:
                # 🔇 DEBUG 레벨로 변경 (매 thinking 파트마다 호출)
                logger.debug(
                    f"[GEMINI THINKING] Processing thinking part with text, signature={bool(thought_signature)}"
                )

                if text == self._last_thinking_text:
                    self._last_thinking_repeat += 1
                    if self._last_thinking_repeat > self._max_thinking_repeats:
                        logger.warning(
                            "[Gemini] Skipping repeated thinking text (%d/%d): %s",
                            self._last_thinking_repeat,
                            self._max_thinking_repeats,
                            text[:80],
                        )
                        return
                else:
                    self._last_thinking_text = text
                    self._last_thinking_repeat = 1

                thought_data = {"type": "thinking", "provider": "google", "text": text}
                if thought_signature:
                    thought_data["thought_signature"] = thought_signature

                content_parts.append(thought_data)
                if events is not None:
                    thinking_event = {"type": "thinking", "provider": "google", "content": text}
                    if thought_signature:
                        thinking_event["thought_signature"] = thought_signature
                        logger.debug("[GEMINI THINKING] Added signature to thinking event")
                    events.append(thinking_event)
            else:
                if thought_signature:
                    content_parts.append(
                        {"type": "text", "provider": "google", "text": text, "thought_signature": thought_signature}
                    )
                else:
                    content_parts.append({"type": "text", "text": text})

                # 🔇 DEBUG 레벨로 변경 (매 콘텐트 파트마다 호출)
                logger.debug(f"[GEMINI CONTENT] Non-thinking text received, len={len(text)}, signature={bool(thought_signature)}")
                if events is not None:
                    content_event = {"type": "content", "content": text}
                    if thought_signature:
                        content_event["provider"] = "google"
                        content_event["thought_signature"] = thought_signature
                    events.append(content_event)
        elif thought_signature and not has_structured_payload:
            # 🚨 CRITICAL: Empty text part with signature - this is the signature part!
            # We need to attach this signature to the previously collected thinking
            # 🔇 INFO로 변경 (signature 관련 중요 정보, 하지만 자주 발생하므로 WARNING은 과다)
            logger.info("[GEMINI SIGNATURE] Found signature in EMPTY text part!")
            thinking_parts = [
                item
                for item in content_parts
                if isinstance(item, dict) and str(item.get("type") or "").strip().lower() == "thinking"
            ]
            if thinking_parts:
                # Add signature to the last thinking part
                thinking_parts[-1]["thought_signature"] = thought_signature
                thinking_parts[-1]["provider"] = "google"
                logger.debug("[GEMINI SIGNATURE] Attached signature to last thinking part")
            # ✅ Preserve signature as an explicit content part (even if empty)
            # to satisfy multi-turn signature requirements.
            content_parts.append({"type": "text", "provider": "google", "text": "", "thought_signature": thought_signature})
            # Also emit a content event so streaming can retain the signature
            if events is not None:
                events.append({"type": "content", "provider": "google", "content": "", "thought_signature": thought_signature})

        inline_data = getattr(part, "inline_data", None)
        if inline_data:
            mime_type = str(getattr(inline_data, "mime_type", None) or getattr(inline_data, "mimeType", "")).strip().lower()
            if mime_type.startswith("image/") and not skip_inline_images:
                # 🔇 DEBUG 레벨로 변경
                logger.debug(
                    f"[Gemini IMAGE] Found inline_data: mime={mime_type}, has_data={bool(getattr(inline_data, 'data', None))}, is_thought={is_thought}"
                )

                # 🚨 CRITICAL: Capture thought_signature for image parts (required for thinking models)
                # Per Gemini docs: "signatures are guaranteed on the first part after thoughts AND every inlineData part"
                image_signature_raw = getattr(part, "thought_signature", None)
                image_signature = None
                if image_signature_raw:
                    if isinstance(image_signature_raw, bytes):
                        image_signature = base64.b64encode(image_signature_raw).decode("utf-8")
                    else:
                        image_signature = image_signature_raw
                    logger.info("[Gemini] Captured thought_signature for image part")

                # Gemini thinking image 구조:
                # - thought=True + signature 없음 -> 중간 추론 이미지(표시/저장 제외)
                # - signature 있음 -> 최종 응답 이미지로 간주(표시/저장)
                if is_thought and not image_signature:
                    logger.info("[Gemini IMAGE] Skipping thought-only interim image part")
                    image_result = None
                else:
                    image_result = await self._handle_inline_image(
                        inline_data,
                        is_thought=is_thought,
                        keep_thought_image=bool(image_signature),
                    )
                if image_result:
                    # ✅ FINAL image - emit as image_url content part (UCF)
                    image_url = image_result["url"]
                    image_part = {
                        "type": "image_url",
                        "image_url": {"url": image_url, "detail": "auto"},
                    }
                    if image_signature:
                        image_part["thought_signature"] = image_signature
                    content_parts.append(image_part)

                    if events is not None:
                        # Stream image part directly (no markdown)
                        events.append(image_part)

                        # ✅ Also send as image_generation event for cognitiveSegments
                        filename = image_url.split("/")[-1]
                        image_event = {
                            "type": "image_generation",
                            "image": {
                                "filename": filename,
                                "filepath": image_result["local_path"],  # ✅ FIX: Use actual storage path
                                "url": image_url,
                                "mime_type": image_result["mime_type"],
                                "markdown": image_result["markdown"],
                                "image_id": image_result.get("image_id"),
                                "source": image_result.get("source"),
                            },
                        }
                        # ✅ Include thought_signature for thinking models (required for multi-turn)
                        if image_signature:
                            image_event["image"]["thought_signature"] = image_signature
                        events.append(image_event)
            elif mime_type.startswith("audio/"):
                logger.info(
                    f"[Gemini AUDIO] Found inline_data audio: mime={mime_type}, has_data={bool(getattr(inline_data, 'data', None))}"
                )
                audio_result = await self._handle_inline_audio(inline_data)
                if audio_result:
                    audio_url = audio_result["url"]
                    audio_part = {
                        "type": "audio_url",
                        "audio_url": {"url": audio_url},
                        "audio_id": audio_result.get("audio_id"),
                        "local_path": audio_result.get("local_path"),
                        "mime_type": audio_result.get("mime_type"),
                    }
                    content_parts.append(audio_part)

                    if events is not None:
                        events.append(audio_part)

                        filename = audio_url.split("/")[-1]
                        audio_event = {
                            "type": "audio_generation",
                            "audio": {
                                "filename": filename,
                                "filepath": audio_result["local_path"],
                                "url": audio_url,
                                "mime_type": audio_result["mime_type"],
                                "audio_id": audio_result.get("audio_id"),
                                "source": audio_result.get("source"),
                            },
                        }
                        events.append(audio_event)

        function_call = getattr(part, "function_call", None)
        if function_call:
            call = self._convert_function_call(function_call, len(tool_calls))

            # ✅ FIX: Capture thought_signature for Gemini Thinking models
            # Required for function calling with thinking models (gemini-2.0-flash-thinking, etc.)
            if thought_signature:
                call["thought_signature"] = thought_signature
                logger.debug(f"[Gemini] Captured thought_signature for function call: {call['name']}")

            tool_use_part: dict[str, Any] = {
                "type": ContentPartType.TOOL_USE.value,
                "name": call["name"],
                "input": call["args"],
            }
            if call.get("id"):
                tool_use_part["id"] = call["id"]
            if thought_signature:
                tool_use_part["thought_signature"] = thought_signature
            content_parts.append(tool_use_part)
            tool_calls.append(call)
            if events is not None:
                event_data = {
                    "type": "tool_call",
                    "id": call["id"],
                    "name": call["name"],
                    "args": call["args"],
                }
                if call.get("original_name"):
                    event_data["original_name"] = call["original_name"]
                if thought_signature:
                    event_data["thought_signature"] = thought_signature
                events.append(event_data)

        executable_code = getattr(part, "executable_code", None)
        if executable_code:
            code = getattr(executable_code, "code", "")
            language = getattr(executable_code, "language", None) or "PYTHON"
            if code and events is not None:
                code_payload = {
                    "language": language,
                    "code": code,
                    "executable_code": {
                        "language": language,
                        "code": code,
                    },
                }
                if thought_signature:
                    code_payload["thought_signature"] = thought_signature
                # ✅ Native tool event: Code execution
                events.append(
                    {
                        "type": "native_tool_call",
                        "tool_name": "code_execution",
                        "provider": "gemini",
                        "data": code_payload,
                    }
                )
                # Backward compatibility
                events.append({"type": "sse", "event": "tool_code", "data": {"language": language, "code": code}})
            if code:
                code_part = {
                    "type": "executable_code",
                    "language": language,
                    "code": code,
                }
                if thought_signature:
                    code_part["thought_signature"] = thought_signature
                content_parts.append(code_part)

        code_execution_result = getattr(part, "code_execution_result", None)
        if code_execution_result:
            output = getattr(code_execution_result, "output", "")
            outcome = getattr(code_execution_result, "outcome", None)
            if (output or outcome) and events is not None:
                result_payload = {
                    "output": output,
                    "code_execution_result": {
                        "output": output,
                    },
                }
                if outcome:
                    result_payload["outcome"] = outcome
                    result_payload["code_execution_result"]["outcome"] = outcome
                if thought_signature:
                    result_payload["thought_signature"] = thought_signature
                # ✅ Native tool result event
                events.append(
                    {
                        "type": "native_tool_result",
                        "tool_name": "code_execution",
                        "provider": "gemini",
                        "data": result_payload,
                    }
                )
                # Backward compatibility
                sse_payload = {"output": output}
                if outcome:
                    sse_payload["outcome"] = outcome
                events.append({"type": "sse", "event": "tool_code_result", "data": sse_payload})
            if output or outcome:
                result_part = {
                    "type": "code_execution_result",
                    "output": output,
                }
                if outcome:
                    result_part["outcome"] = outcome
                if thought_signature:
                    result_part["thought_signature"] = thought_signature
                content_parts.append(result_part)

    async def _handle_inline_image(
        self, inline_data: Any, is_thought: bool = False, keep_thought_image: bool = False
    ) -> dict[str, Any] | None:
        """
        Gemini API 응답의 inline_data 이미지를 처리합니다.

        ⚠️ 중요: Gemini는 타일링된 이미지를 inline_data로 반환하지 않습니다.
        inline_data는 Gemini가 생성한 이미지(imagen 등)만 포함합니다.

        이 함수는 이미지 생성 모델(imagen)의 결과만 처리하며,
        vision 입력 이미지의 타일은 여기서 처리되지 않습니다.

        Args:
            inline_data: Gemini API 응답의 inline_data 객체
            is_thought: thinking 단계 이미지 여부. True면 저장하지 않고 None 반환

        Returns:
            저장 결과 dict {"markdown": str, "local_path": str, "url": str, "mime_type": str} 또는 None
        """
        # 🚨 IMPORTANT:
        # 일반 모델의 thinking image는 중간 산출물일 수 있어 저장하지 않음.
        # 단, image generation 전용 모델(예: gemini-3-pro-image-preview)은
        # 최종 이미지가 thought 파트로 전달될 수 있어 보존해야 함.
        if is_thought and not keep_thought_image:
            logger.info("[Gemini IMAGE] Skipping interim thinking image - not persisted")
            return None

        try:
            mime_type = getattr(inline_data, "mime_type", "image/png") or "image/png"
            data = getattr(inline_data, "data", None)
            if data is None:
                return None

            if isinstance(data, bytes):
                b64_data = base64.b64encode(data).decode("utf-8")
            else:
                b64_data = data

            # 이미지 해시로 중복 체크. Gallery asset metadata is scoped,
            # so cache identity must include runtime owner scope.
            import hashlib

            image_hash = hashlib.md5(
                b64_data.encode() if isinstance(b64_data, str) else b64_data,
                usedforsecurity=False,
            ).hexdigest()
            user_id = resolve_runtime_scope_value(self.config, "user_id", "runtime_user_id")
            ai_instance_id = resolve_runtime_scope_value(self.config, "ai_instance_id", "runtime_ai_instance_id")
            session_id = resolve_runtime_scope_value(self.config, "session_id", "runtime_session_id")
            image_cache_key = (image_hash, str(user_id or ""), str(ai_instance_id or ""), str(session_id or ""))

            # 세션별 이미지 캐시 (인스턴스 변수로 관리)
            if not hasattr(self, "_image_cache"):
                self._image_cache = {}

            # 이미 저장된 이미지면 같은 owner scope의 캐시에서만 반환
            if image_cache_key in self._image_cache:
                cached_result = self._image_cache[image_cache_key]
                logger.info(f"[Gemini] Skipping duplicate image (hash: {image_hash[:8]}...), using scoped cached result")
                return cached_result

            # ✅ StorageService를 사용하여 영구 저장 (Gallery에서 관리)
            try:
                from kait_os_main.modules.image_manager.services.storage import StorageService

                storage = StorageService()
                result = await storage.save_base64_image(
                    b64_data=b64_data,
                    source="gemini_imagen",
                    title=f"Gemini Image {int(time.time() * 1000)}",
                    model=self.model,
                    mime_type=mime_type,
                    user_id=user_id,
                    owner_ai_instance_id=ai_instance_id,
                    created_by_ai_instance_id=ai_instance_id,
                    session_id=session_id,
                    asset_role="generated_output",
                )

                if result.get("success"):
                    file_url = result["url"]
                    local_path = result["local_path"]
                    gallery_event_payload = build_gallery_asset_event_payload(
                        asset_id=result["image_id"],
                        media_type="image",
                        source="gemini_imagen",
                        metadata={
                            "owner_user_id": user_id,
                            "owner_ai_instance_id": ai_instance_id,
                            "created_by_ai_instance_id": ai_instance_id,
                            "session_id": session_id,
                            "asset_role": "generated_output",
                            "visibility": "ai_scoped" if ai_instance_id else ("private_user" if user_id else "legacy_unscoped"),
                            "scope_kind": "ai" if ai_instance_id else ("user" if user_id else "legacy_unscoped"),
                        },
                    )
                    image_result = {
                        "markdown": build_image_markdown(file_url),
                        "local_path": local_path,
                        "url": file_url,
                        "mime_type": mime_type,
                        "image_id": result.get("image_id"),
                        "source": "gemini_imagen",
                        "asset": gallery_event_payload["asset"],
                        **gallery_event_payload["asset"],
                    }
                    self._image_cache[image_cache_key] = image_result
                    logger.info(f"[Gemini] Saved image to Gallery: {result['image_id']} (hash: {image_hash[:8]}...)")
                    return image_result
                else:
                    logger.warning(f"[Gemini] StorageService failed: {result.get('error')}, falling back to temp")
            except Exception as storage_exc:
                logger.warning(f"[Gemini] StorageService unavailable: {storage_exc}, falling back to temp")

            # Fallback: 임시 디렉토리에 저장 (StorageService 실패 시)
            temp_dir = Path(tempfile.gettempdir()) / "kait_gemini_images"
            temp_dir.mkdir(exist_ok=True)

            ext = mime_type.split("/")[-1] if "/" in mime_type else "png"
            filename = f"gemini_image_{int(time.time() * 1000)}.{ext}"
            filepath = temp_dir / filename

            with open(filepath, "wb") as f:
                f.write(base64.b64decode(b64_data))

            file_url = f"/api/v1/static/gemini_images/{filename}"

            image_result = {
                "markdown": build_image_markdown(file_url),
                "local_path": str(filepath),
                "url": file_url,
                "mime_type": mime_type,
                "source": "gemini_imagen",
            }

            # 캐시에 저장
            self._image_cache[image_cache_key] = image_result

            logger.info(f"[Gemini] Saved to temp (fallback): {filename} ({mime_type}), hash: {image_hash[:8]}...")
            return image_result
        except Exception as exc:  # pragma: no cover - logging side effect
            logger.error("[Gemini] Failed to process inline image: %s", exc)
            return None

    async def _handle_inline_audio(self, inline_data: Any) -> dict[str, Any] | None:
        """
        Gemini API 응답의 inline_data 오디오 바이너리를 처리하여 로컬 갤러리에 저장합니다.
        """
        try:
            mime_type = getattr(inline_data, "mime_type", "audio/mpeg") or "audio/mpeg"
            data = getattr(inline_data, "data", None)
            if data is None:
                return None

            if isinstance(data, bytes):
                audio_bytes = data
            else:
                audio_bytes = base64.b64decode(data)

            import hashlib
            audio_hash = hashlib.md5(audio_bytes, usedforsecurity=False).hexdigest()

            user_id = resolve_runtime_scope_value(self.config, "user_id", "runtime_user_id")
            ai_instance_id = resolve_runtime_scope_value(self.config, "ai_instance_id", "runtime_ai_instance_id")
            session_id = resolve_runtime_scope_value(self.config, "session_id", "runtime_session_id")

            if not hasattr(self, "_audio_cache"):
                self._audio_cache = {}

            audio_cache_key = (audio_hash, str(user_id or ""), str(ai_instance_id or ""), str(session_id or ""))
            if audio_cache_key in self._audio_cache:
                cached_result = self._audio_cache[audio_cache_key]
                logger.info(f"[Gemini] Skipping duplicate audio (hash: {audio_hash[:8]}...), using cached result")
                return cached_result

            try:
                from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorageService
                storage = AudioStorageService()
                result = await storage.save_audio_bytes(
                    audio_bytes=audio_bytes,
                    source="gemini_lyria",
                    title=f"Gemini Lyria Audio {int(time.time() * 1000)}",
                    model=self.model,
                    mime_type=mime_type,
                    user_id=user_id,
                    owner_ai_instance_id=ai_instance_id,
                    created_by_ai_instance_id=ai_instance_id,
                    session_id=session_id,
                )
                if result.get("success"):
                    audio_id = result["audio_id"]
                    file_url = result["url"]

                    # 로컬 실경로 확보 시도
                    local_path = ""
                    try:
                        info = await storage.get_asset_info(audio_id)
                        # storage key가 "uuid.mp3" 형식이므로 스토리지 베이스 디렉토리에서 검색
                        if hasattr(storage._storage, "root_dir") or hasattr(storage._storage, "_root_dir"):
                            root_dir = getattr(storage._storage, "root_dir", None) or getattr(storage._storage, "_root_dir", None)
                            if root_dir:
                                local_path = str(Path(root_dir) / info.get("storage_key", ""))
                    except Exception:
                        pass

                    # ✅ AssetsService를 통한 로컬 자원 Ingest 보강
                    try:
                        assets_service = service_ports.get_assets_service()
                        ingest_ctx = {
                            "db": resolve_runtime_scope_value(self.config, "db"),
                            "user": user_id,
                            "session_id": session_id,
                        }
                        asset_uri = f"assets://audio/{audio_id}"
                        await assets_service.ingest({
                            "source": {
                                "kind": "runtime_asset",
                                "value": asset_uri
                            }
                        }, context=ingest_ctx)
                        logger.info(f"[Gemini] Successfully registered audio asset via AssetsService: {audio_id}")
                    except Exception as assets_exc:
                        logger.warning(f"[Gemini] AssetsService Ingest skipped/failed: {assets_exc}")

                    audio_result = {
                        "url": file_url,
                        "local_path": local_path or file_url,
                        "mime_type": mime_type,
                        "audio_id": audio_id,
                        "source": "gemini_lyria",
                    }
                    self._audio_cache[audio_cache_key] = audio_result
                    logger.info(f"[Gemini] Saved audio to Gallery: {audio_id} (hash: {audio_hash[:8]}...)")
                    return audio_result
            except Exception as storage_exc:
                logger.warning(f"[Gemini] AudioStorageService unavailable: {storage_exc}, falling back to temp")

            # Fallback: 임시 디렉토리 저장
            temp_dir = Path(tempfile.gettempdir()) / "kait_gemini_audios"
            temp_dir.mkdir(exist_ok=True)
            ext = "wav" if "wav" in mime_type else "mp3"
            filename = f"gemini_audio_{int(time.time() * 1000)}.{ext}"
            filepath = temp_dir / filename
            filepath.write_bytes(audio_bytes)

            file_url = f"/api/v1/static/gemini_audios/{filename}"
            audio_result = {
                "url": file_url,
                "local_path": str(filepath),
                "mime_type": mime_type,
                "source": "gemini_lyria",
            }
            self._audio_cache[audio_cache_key] = audio_result
            logger.info(f"[Gemini] Saved audio to temp (fallback): {filename} ({mime_type})")
            return audio_result
        except Exception as exc:
            logger.error("[Gemini] Failed to process inline audio: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    def _serialize_google_payload(self, payload: Any) -> Any:
        if payload is None or payload == {} or payload == []:
            return None

        if isinstance(payload, (dict, list, str, int, float, bool)):
            return payload

        for attr in ("to_dict", "model_dump"):
            handler = getattr(payload, attr, None)
            if callable(handler):
                try:
                    result = handler()
                    if result is not None:
                        return result
                except Exception:
                    continue

        for attr in ("model_dump_json", "to_json"):
            handler = getattr(payload, attr, None)
            if callable(handler):
                try:
                    payload_json = handler()
                    if isinstance(payload_json, str):
                        return json.loads(payload_json)
                except Exception:
                    continue

        try:
            return json.loads(json.dumps(payload, default=lambda o: getattr(o, "__dict__", str(o))))
        except Exception:
            logger.warning("[Gemini] Could not serialize payload of type %s", type(payload))
            return None

    def _extract_merged_metadata_payload(self, payload: Any, *field_names: str) -> dict[str, Any] | None:
        merged_payload: dict[str, Any] = {}

        def _resolve_field(source: Any) -> dict[str, Any] | None:
            for field_name in field_names:
                serialized = self._serialize_google_payload(self._get_attr_or_item(source, field_name))
                if isinstance(serialized, dict) and serialized:
                    return serialized
            return None

        candidates = self._get_attr_or_item(payload, "candidates", []) or []
        for candidate in candidates:
            candidate_payload = _resolve_field(candidate)
            if candidate_payload:
                merged_payload = deep_merge(merged_payload, candidate_payload)

        top_level_payload = _resolve_field(payload)
        if top_level_payload:
            merged_payload = deep_merge(merged_payload, top_level_payload)

        return merged_payload or None

    def _extract_grounding_metadata_payload(self, payload: Any) -> dict[str, Any] | None:
        return self._extract_merged_metadata_payload(payload, "grounding_metadata", "groundingMetadata")

    def _extract_url_context_metadata_payload(self, payload: Any) -> dict[str, Any] | None:
        return self._extract_merged_metadata_payload(payload, "url_context_metadata", "urlContextMetadata")

    async def generate_images(self, prompt: str, *, number_of_images: int = 1, aspect_ratio: str = "1:1", image_size: str | None = None) -> list[bytes]:
        """Generate images using Google's Imagen 4 model via SDK."""
        config_args = {
            "number_of_images": number_of_images,
            "aspect_ratio": aspect_ratio,
        }
        if image_size:
            config_args["image_size"] = image_size

        final_config = genai_types.GenerateImagesConfig(**config_args)

        last_error = None
        for attempt in range(RETRY_CONFIG["max_retries"] + 1):
            try:
                with _suppress_known_google_sdk_warnings():
                    response = await self.client.aio.models.generate_images(
                        model=self.model,
                        prompt=prompt,
                        config=final_config,
                    )

                    image_bytes_list = []
                    for generated in getattr(response, "generated_images", []):
                        img = getattr(generated, "image", None)
                        if img:
                            img_bytes = getattr(img, "image_bytes", None) or getattr(img, "imageBytes", None)
                            if img_bytes:
                                image_bytes_list.append(img_bytes)
                    return image_bytes_list
            except Exception as e:
                last_error = e
                if not _is_retryable_error(e) or attempt >= RETRY_CONFIG["max_retries"]:
                    logger.error("[Gemini Imagen] Non-retryable error or max retries: %s", e)
                    raise
                backoff = _calculate_backoff(attempt)
                await asyncio.sleep(backoff)
        raise last_error or RuntimeError("Unexpected retry loop exit")
