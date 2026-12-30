"""Google provider config/tool helpers (logic-preserving extraction)."""

import json
import logging
import os
import re
from typing import Any
from urllib.parse import urlparse, urlunparse

from google.genai import types as genai_types
from google.genai.types import GoogleSearch, Tool, ToolCodeExecution

from kait_os_main.core.llm_direct.schema_dialects.gemini import convert_json_schema_to_gemini_schema
from kait_os_main.core.llm_direct.token_policies.google_media import normalize_google_media_resolution_level

from kait_os_main.core.llm_direct.token_policies import (
    resolve_adaptive_output_budget,
    resolve_manifest_model_max_output,
)
from kait_os_main.core.llm_direct.utils import (
    clamp_level_to_supported,
    normalize_thinking_effort,
    resolve_budget_from_effort,
)

logger = logging.getLogger(__name__)


class GoogleProviderConfigToolsMixin:
    _SAFETY_CATEGORY_ALIASES: dict[str, str] = {
        "HARASSMENT": "HARM_CATEGORY_HARASSMENT",
        "HARM_CATEGORY_HARASSMENT": "HARM_CATEGORY_HARASSMENT",
        "HATE_SPEECH": "HARM_CATEGORY_HATE_SPEECH",
        "HARM_CATEGORY_HATE_SPEECH": "HARM_CATEGORY_HATE_SPEECH",
        "SEXUALLY_EXPLICIT": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "SEXUAL": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "HARM_CATEGORY_SEXUALLY_EXPLICIT": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "DANGEROUS": "HARM_CATEGORY_DANGEROUS_CONTENT",
        "DANGEROUS_CONTENT": "HARM_CATEGORY_DANGEROUS_CONTENT",
        "HARM_CATEGORY_DANGEROUS_CONTENT": "HARM_CATEGORY_DANGEROUS_CONTENT",
    }
    _SAFETY_THRESHOLD_ALIASES: dict[str, str] = {
        "OFF": "OFF",
        "BLOCK_NONE": "BLOCK_NONE",
        "BLOCK_FEW": "BLOCK_ONLY_HIGH",
        "BLOCK_ONLY_HIGH": "BLOCK_ONLY_HIGH",
        "BLOCK_SOME": "BLOCK_MEDIUM_AND_ABOVE",
        "BLOCK_MEDIUM_AND_ABOVE": "BLOCK_MEDIUM_AND_ABOVE",
        "BLOCK_MOST": "BLOCK_LOW_AND_ABOVE",
        "BLOCK_LOW_AND_ABOVE": "BLOCK_LOW_AND_ABOVE",
        "HARM_BLOCK_THRESHOLD_UNSPECIFIED": "HARM_BLOCK_THRESHOLD_UNSPECIFIED",
        "UNSPECIFIED": "HARM_BLOCK_THRESHOLD_UNSPECIFIED",
    }

    @staticmethod
    def _supports_structured_output_with_tools(model_name: str | None) -> bool:
        """
        Structured output + tools compatibility gate.

        Official preview support is limited to Gemini 3.1 Pro Preview and Gemini 3 Flash Preview.
        Other models keep tools disabled in structured output mode.
        """
        model_lower = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return model_lower.startswith("gemini-3.1-pro-preview") or model_lower.startswith("gemini-3-flash-preview")

    @staticmethod
    def _uses_sampling_parameter_deprecation(model_name: str | None) -> bool:
        """Return whether Google ignores/deprecates temperature, top_p, and top_k."""
        normalized = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-4", "gemini4", "gemini-3.6-flash", "gemini-3.8-flash"))

    @staticmethod
    def _uses_thinking_level_api(model_name: str | None) -> bool:
        """Return whether the model family controls thinking via thinking_level.

        Gemini 4 (Carbon/Neon/Hydrogen)와 Gemini 3 계열은 thinking_budget이 아니라
        thinking_level(low/medium/high[/xhigh])로 사고 깊이를 제어한다.
        gemini-nano-banana-2.1은 이름이 gemini-3로 시작하지 않지만 모델 페이지가
        thinking level(minimal/medium/high)을 명시하므로 같은 경로를 쓴다.
        """
        normalized = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-4", "gemini4", "gemini-3", "gemini3", "gemini-nano-banana"))

    @staticmethod
    def _requires_thinking_level_api(model_name: str | None) -> bool:
        """Return whether a silent thinking_budget fallback would corrupt thinking control.

        Gemini 4와 Gemini 3.8 Flash는 level-only 모델이다. SDK가 thinking_level을
        지원하지 않으면 budget으로 조용히 대체하지 말고 명시적으로 실패해야 한다.
        """
        normalized = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-4", "gemini4", "gemini-3.8-flash"))

    @staticmethod
    def _supported_thinking_levels(model_name: str | None) -> tuple[str, ...]:
        """
        Return supported thinking levels for models using the thinking_level API.

        문서 기준 (ai.google.dev/gemini-api/docs/thinking):
        - Gemini 4 Carbon/Argon: low/medium/high (server default: medium)
        - Gemini 4 Neon/Hydrogen: low/medium/high/xhigh (server default: high)
        - Gemini 3.8 Flash: low/medium/high (server default: medium)
        - Gemini 3.6 Flash / 3.5 Flash-Lite: minimal/low/medium/high
        - Gemini 3.1 Pro: low/medium/high
        - Gemini 3 Pro: low/high
        - Gemini 3 Flash / Flash-Lite 계열: minimal/low/medium/high
        - Gemini 3.1 Flash Lite Image: minimal/high (문서 표에 명시)
        - Nano Banana 2.1: minimal/medium/high (모델 페이지: medium이 기본)
        """
        model_lower = (model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        if model_lower.startswith(("gemini-4-neon", "gemini-4-hydrogen")):
            return ("low", "medium", "high", "xhigh")
        if model_lower.startswith(("gemini-4-carbon", "gemini-4-argon")):
            return ("low", "medium", "high")
        if model_lower.startswith("gemini-3.8-flash"):
            return ("low", "medium", "high")
        # 이미지 모델은 일반 flash 분기보다 먼저 걸러야 한다(문서상 레벨 집합이 더 좁다).
        if model_lower.startswith("gemini-3.1-flash-lite-image"):
            return ("minimal", "high")
        if model_lower.startswith("gemini-nano-banana-2.1"):
            return ("minimal", "medium", "high")
        if model_lower.startswith(("gemini-3.6-flash", "gemini-3.5-flash-lite")):
            return ("minimal", "low", "medium", "high")
        if "gemini-3.1-pro" in model_lower:
            return ("low", "medium", "high")
        if "gemini-3" in model_lower and "flash" in model_lower:
            return ("minimal", "low", "medium", "high")
        return ("low", "high")

    @staticmethod
    def _gemini25_thinking_budget_contract(model_name: str | None) -> tuple[int, int, bool]:
        model_lower = (model_name or "").lower()
        if "gemini-2.5-pro" in model_lower:
            return 128, 32768, False
        if "gemini-2.5-flash" in model_lower:
            return 0, 24576, True
        return 0, 32768, True

    @staticmethod
    def _parse_store_names(raw_value: Any) -> list[str]:
        if isinstance(raw_value, str):
            return [s.strip() for s in raw_value.split(",") if s.strip()]
        if isinstance(raw_value, list):
            return [str(s).strip() for s in raw_value if str(s).strip()]
        return []

    @staticmethod
    def _as_bool(raw_value: Any) -> bool | None:
        if isinstance(raw_value, bool):
            return raw_value
        if isinstance(raw_value, str):
            lowered = raw_value.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                return True
            if lowered in {"0", "false", "no", "off"}:
                return False
        return None

    @staticmethod
    def _as_non_empty_text(raw_value: Any) -> str | None:
        if raw_value is None:
            return None
        text = str(raw_value).strip()
        return text or None

    @staticmethod
    def _as_dict(raw_value: Any) -> dict[str, Any] | None:
        return raw_value if isinstance(raw_value, dict) else None

    @classmethod
    def _first_dict(cls, *values: Any) -> dict[str, Any] | None:
        for value in values:
            resolved = cls._as_dict(value)
            if resolved is not None:
                return resolved
        return None

    @staticmethod
    def _first_value(*values: Any) -> Any:
        for value in values:
            if value is not None:
                return value
        return None

    def _supports_google_maps(self) -> bool:
        if self._model_supports is not None:
            return self.supports_capability("google_maps")

        model_lower = (self.model or "").lower().replace("models/", "").replace("tunedmodels/", "")
        if model_lower.startswith("gemini-3") or model_lower.startswith("gemini-2.5-flash-image"):
            return False
        return any(
            model_lower.startswith(prefix)
            for prefix in (
                "gemini-2.5-pro",
                "gemini-2.5-flash-lite",
                "gemini-2.5-flash",
                "gemini-2.0-flash",
            )
        ) and not model_lower.startswith("gemini-2.0-flash-lite")

    def _supports_file_search(self) -> bool:
        if self._model_supports is not None:
            return self.supports_capability("file_search")

        model_lower = (self.model or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return any(
            model_lower.startswith(prefix)
            for prefix in (
                "gemini-3.1-pro-preview",
                "gemini-3-pro-preview",
                "gemini-3-flash-preview",
                "gemini-2.5-pro",
                "gemini-2.5-flash-lite",
            )
        )

    def _extract_native_tool_requests(self) -> dict[str, Any]:
        processor_config = self.config.get("config", self.config)
        configured_tools = self.config.get("tools") or []
        file_search_config = self._first_dict(processor_config.get("file_search"), processor_config.get("fileSearch"))

        requests: dict[str, Any] = {
            "google_search": bool(processor_config.get("use_google_search")),
            "code_execution": bool(processor_config.get("use_code_execution")),
            "url_context": bool(processor_config.get("use_url_context")),
            "google_maps": bool(processor_config.get("use_google_maps")),
            "google_maps_enable_widget": bool(
                self._first_value(
                    self._as_bool(processor_config.get("google_maps_enable_widget")),
                    self._as_bool(processor_config.get("google_maps_enableWidget")),
                    self._as_bool(processor_config.get("enable_google_maps_widget")),
                    self._as_bool(processor_config.get("enableGoogleMapsWidget")),
                )
            ),
            "file_search": False,
            "file_search_store_names": self._parse_store_names(
                self._first_value(
                    processor_config.get("file_search_store_names"),
                    processor_config.get("file_search_stores"),
                    file_search_config.get("file_search_store_names") if file_search_config else None,
                    file_search_config.get("fileSearchStoreNames") if file_search_config else None,
                    file_search_config.get("stores") if file_search_config else None,
                    file_search_config.get("store_names") if file_search_config else None,
                )
            ),
            "file_search_metadata_filter": self._as_non_empty_text(
                self._first_value(
                    processor_config.get("file_search_metadata_filter"),
                    processor_config.get("fileSearchMetadataFilter"),
                    file_search_config.get("metadata_filter") if file_search_config else None,
                    file_search_config.get("metadataFilter") if file_search_config else None,
                )
            ),
        }

        if requests["file_search_store_names"]:
            requests["file_search"] = True

        for tool in configured_tools:
            if not isinstance(tool, dict):
                continue

            tool_type = tool.get("type")
            tool_payload: dict[str, Any] | None = None
            if not tool_type:
                raw_tool_type = self._first_value(
                    "google_search" if "google_search" in tool or "googleSearch" in tool else None,
                    "code_execution" if "code_execution" in tool or "codeExecution" in tool else None,
                    "url_context" if "url_context" in tool or "urlContext" in tool else None,
                    "google_maps" if "google_maps" in tool or "googleMaps" in tool else None,
                    "file_search" if "file_search" in tool or "fileSearch" in tool else None,
                )
                if raw_tool_type:
                    tool_type = raw_tool_type
                    tool_payload = self._first_dict(
                        tool.get(tool_type),
                        tool.get(
                            {
                                "google_search": "googleSearch",
                                "code_execution": "codeExecution",
                                "url_context": "urlContext",
                                "google_maps": "googleMaps",
                                "file_search": "fileSearch",
                            }.get(tool_type, "")
                        ),
                    )

            if tool_type in ("grounding", "google_search"):
                requests["google_search"] = True
            elif tool_type == "code_execution":
                requests["code_execution"] = True
            elif tool_type in ("url_context", "url-context"):
                requests["url_context"] = True
            elif tool_type in ("google_maps", "maps_grounding"):
                requests["google_maps"] = True
                maps_payload = tool_payload or {}
                enable_widget = self._first_value(
                    self._as_bool(tool.get("enable_widget")),
                    self._as_bool(tool.get("enableWidget")),
                    self._as_bool(maps_payload.get("enable_widget")),
                    self._as_bool(maps_payload.get("enableWidget")),
                )
                if enable_widget is True:
                    requests["google_maps_enable_widget"] = True
            elif tool_type == "file_search":
                requests["file_search"] = True
                file_search_payload = tool_payload or {}
                requests["file_search_store_names"].extend(
                    self._parse_store_names(
                        self._first_value(
                            tool.get("file_search_store_names"),
                            tool.get("stores"),
                            tool.get("store_names"),
                            tool.get("fileSearchStoreNames"),
                            file_search_payload.get("file_search_store_names"),
                            file_search_payload.get("fileSearchStoreNames"),
                        )
                    )
                )
                metadata_filter = self._as_non_empty_text(
                    self._first_value(
                        tool.get("metadata_filter"),
                        tool.get("metadataFilter"),
                        file_search_payload.get("metadata_filter"),
                        file_search_payload.get("metadataFilter"),
                    )
                )
                if metadata_filter is not None:
                    requests["file_search_metadata_filter"] = metadata_filter

        requests["file_search_store_names"] = list(dict.fromkeys(requests["file_search_store_names"]))
        # Subagent worker turns: immutable capability predicate on the resolved
        # native request flags (canonical identities), after every alias above.
        from kait_os_main.core.agents.worker_adapter import filter_worker_native_requests

        return filter_worker_native_requests(self.config, requests)

    def _resolve_google_maps_lat_lng(self, config_data: dict[str, Any]) -> dict[str, float] | None:
        processor_config = config_data.get("config", config_data)
        tool_config = self._first_dict(config_data.get("tool_config"), config_data.get("toolConfig"))
        retrieval_config = self._first_dict(
            tool_config.get("retrieval_config") if tool_config else None,
            tool_config.get("retrievalConfig") if tool_config else None,
            processor_config.get("retrieval_config"),
            processor_config.get("retrievalConfig"),
        )
        lat_lng = self._first_dict(
            retrieval_config.get("lat_lng") if retrieval_config else None,
            retrieval_config.get("latLng") if retrieval_config else None,
            processor_config.get("lat_lng"),
            processor_config.get("latLng"),
        )
        if not lat_lng:
            return None

        latitude = self._first_value(lat_lng.get("latitude"), lat_lng.get("lat"))
        longitude = self._first_value(lat_lng.get("longitude"), lat_lng.get("lng"), lat_lng.get("lon"))
        if latitude is None or longitude is None:
            return None

        try:
            return {
                "latitude": float(latitude),
                "longitude": float(longitude),
            }
        except (TypeError, ValueError):
            logger.warning("[Gemini] Invalid Google Maps lat/lng payload: %s", lat_lng)
            return None

    def _next_stream_tool_call_sequence(self) -> int:
        """
        Return a monotonic per-stream sequence number for tool_call IDs.

        The counter is expected to be reset when a new stream starts.
        """
        current = int(getattr(self, "_stream_tool_call_seq", 0) or 0)
        setattr(self, "_stream_tool_call_seq", current + 1)
        return current

    def _extract_config(self) -> tuple[str | None, dict[str, Any]]:
        """
        Extract base_url and extra config from nested config structure.

        Returns:
            Tuple of (base_url, extra_config dict)
        """
        if not self.config:
            return None, {}

        # Support nested config structure (from llm_factory)
        nested_config = self.config.get("config", {})

        # Merge: nested config takes priority
        base_url = nested_config.get("base_url") or self.config.get("base_url")

        extra = {
            "vertexai": nested_config.get("vertexai") or self.config.get("vertexai", False),
            "api_version": nested_config.get("api_version") or self.config.get("api_version", "v1"),
            "service_account_json": nested_config.get("service_account_json") or self.config.get("service_account_json"),
            "service_account_path": nested_config.get("service_account_path") or self.config.get("service_account_path"),
            "project_id": nested_config.get("project_id") or self.config.get("project_id") or self.config.get("project"),
            "location": nested_config.get("location") or self.config.get("location", "us-central1"),
            "bearer_token": nested_config.get("bearer_token") or self.config.get("bearer_token"),
            "oauth_token": nested_config.get("oauth_token") or self.config.get("oauth_token"),
            "extra_headers": nested_config.get("extra_headers") or self.config.get("extra_headers"),
        }

        return base_url, extra

    def _normalize_base_url(self, base_url: str | None) -> tuple[str | None, str | None]:
        """
        Strip trailing version segments from base_url and return inferred api_version.
        Example: http://host:8317/v1beta -> (http://host:8317, "v1beta")
        """
        if not base_url or "://" not in base_url:
            return base_url, None

        parsed = urlparse(base_url)
        path = (parsed.path or "").rstrip("/")
        inferred = None
        for v_tag in ("/v1beta1", "/v1beta", "/v1"):
            if path.endswith(v_tag):
                path = path[: -len(v_tag)]
                inferred = v_tag.lstrip("/")
                break

        normalized = urlunparse(parsed._replace(path=path))
        return normalized.rstrip("/"), inferred

    @staticmethod
    def _is_gemini_20_model(model_name: str | None) -> bool:
        return "gemini-2.0" in (model_name or "").lower()

    @staticmethod
    def _inject_property_ordering(schema: Any) -> Any:
        if isinstance(schema, dict):
            properties = schema.get("properties")
            if isinstance(properties, dict) and properties:
                schema["propertyOrdering"] = list(properties.keys())
                for child in properties.values():
                    GoogleProviderConfigToolsMixin._inject_property_ordering(child)

            additional_properties = schema.get("additionalProperties")
            if isinstance(additional_properties, dict):
                GoogleProviderConfigToolsMixin._inject_property_ordering(additional_properties)

            items = schema.get("items")
            if isinstance(items, dict):
                GoogleProviderConfigToolsMixin._inject_property_ordering(items)

            prefix_items = schema.get("prefixItems")
            if isinstance(prefix_items, list):
                for item in prefix_items:
                    GoogleProviderConfigToolsMixin._inject_property_ordering(item)
        elif isinstance(schema, list):
            for item in schema:
                GoogleProviderConfigToolsMixin._inject_property_ordering(item)
        return schema

    def _resolve_structured_output_schema(self, config_data: dict[str, Any]) -> dict[str, Any] | None:
        schema = (
            self.response_schema
            or config_data.get("response_json_schema")
            or config_data.get("responseJsonSchema")
            or config_data.get("response_schema")
            or config_data.get("responseSchema")
        )
        return schema if isinstance(schema, dict) and schema else None

    def _prepare_structured_output_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        defs = schema.get("$defs") or schema.get("definitions") or {}
        cleaned_schema = convert_json_schema_to_gemini_schema(schema, defs, uppercase_types=True)
        if self._is_gemini_20_model(self.model):
            cleaned_schema = self._inject_property_ordering(cleaned_schema)
        return cleaned_schema

    @classmethod
    def _normalize_safety_category(cls, raw_value: Any) -> str | None:
        if raw_value is None:
            return None
        normalized = str(raw_value).strip().upper()
        if not normalized:
            return None
        normalized = normalized.replace("-", "_").replace(" ", "_")
        return cls._SAFETY_CATEGORY_ALIASES.get(normalized)

    @classmethod
    def _normalize_safety_threshold(cls, raw_value: Any) -> str | None:
        if raw_value is None:
            return None
        normalized = str(raw_value).strip().upper()
        if not normalized:
            return None
        normalized = normalized.replace("-", "_").replace(" ", "_")
        return cls._SAFETY_THRESHOLD_ALIASES.get(normalized)

    def _build_safety_settings(self, config_data: dict[str, Any]) -> list[Any] | None:
        raw_settings = self._first_value(
            config_data.get("safety_settings"),
            config_data.get("safetySettings"),
        )
        if raw_settings is None:
            return None

        raw_entries: list[dict[str, Any]] = []
        if isinstance(raw_settings, list):
            raw_entries = [item for item in raw_settings if isinstance(item, dict)]
        elif isinstance(raw_settings, dict):
            for category_key, threshold_value in raw_settings.items():
                if isinstance(threshold_value, dict):
                    threshold_value = self._first_value(
                        threshold_value.get("threshold"),
                        threshold_value.get("value"),
                    )
                raw_entries.append(
                    {
                        "category": category_key,
                        "threshold": threshold_value,
                    }
                )
        else:
            logger.warning("[Gemini] Ignoring unsupported safety_settings payload: %r", raw_settings)
            return None

        safety_setting_cls = getattr(genai_types, "SafetySetting", None)
        harm_category_enum = getattr(genai_types, "HarmCategory", None)
        harm_threshold_enum = getattr(genai_types, "HarmBlockThreshold", None)

        safety_settings: list[Any] = []
        for raw_entry in raw_entries:
            category_name = self._normalize_safety_category(
                self._first_value(raw_entry.get("category"), raw_entry.get("harm_category"))
            )
            threshold_name = self._normalize_safety_threshold(
                self._first_value(raw_entry.get("threshold"), raw_entry.get("block_threshold"))
            )
            if category_name is None or threshold_name is None:
                continue

            category_value = getattr(harm_category_enum, category_name, category_name) if harm_category_enum else category_name
            threshold_value = (
                getattr(harm_threshold_enum, threshold_name, threshold_name) if harm_threshold_enum else threshold_name
            )

            if safety_setting_cls is not None:
                try:
                    safety_settings.append(
                        safety_setting_cls(
                            category=category_value,
                            threshold=threshold_value,
                        )
                    )
                    continue
                except Exception as exc:
                    logger.warning("[Gemini] Failed to build SafetySetting(%s, %s): %s", category_name, threshold_name, exc)

            safety_settings.append(
                {
                    "category": category_value,
                    "threshold": threshold_value,
                }
            )

        return safety_settings or None

    def _resolve_max_tokens(self) -> int:
        """Return explicit-first, model-aware output budget for Gemini requests."""
        try:
            manifest = self.manifest
        except AttributeError:
            # Some focused contract tests construct providers without BaseLLMProvider.__init__.
            manifest = None
        return resolve_adaptive_output_budget(
            explicit_values=(
                self.config.get("max_tokens"),
                self.config.get("output_token_limit"),
                self.config.get("max_output_tokens"),
                os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS"),
            ),
            model_max_output=resolve_manifest_model_max_output(manifest, self.model),
        )

    @staticmethod
    def _is_flash_family_model(model_name: str | None) -> bool:
        return "flash" in (model_name or "").lower()

    @staticmethod
    def _is_gemini3_tool_combination_model(model_name: str | None) -> bool:
        """Return whether generateContent built-in + function tool combination is supported.

        Gemini 4 계열도 내장 도구와 함수 선언을 함께 쓰는 tool context 순환을 지원한다.
        """
        normalized = str(model_name or "").lower().replace("models/", "").replace("tunedmodels/", "")
        return normalized.startswith(("gemini-4", "gemini4", "gemini-3", "gemini3"))

    def _normalize_reasoning_effort(self, effort: Any, *, is_gemini_3_flash: bool) -> str:
        """Normalize reasoning effort token (CLIProxy-aligned; no provider-specific downgrades)."""
        _ = is_gemini_3_flash  # kept for backward-compatible signature
        return normalize_thinking_effort(effort, default="auto")

    @staticmethod
    def _restore_model_field_alias(model_obj: Any, value: Any, *field_names: str) -> None:
        if value is None:
            return

        restored_fields: list[str] = []
        for field_name in field_names:
            if not isinstance(field_name, str) or not field_name:
                continue
            if getattr(model_obj, field_name, None) is None:
                object.__setattr__(model_obj, field_name, value)
            if getattr(model_obj, field_name, None) is not None:
                restored_fields.append(field_name)

        fields_set = getattr(model_obj, "model_fields_set", None)
        if isinstance(fields_set, set):
            fields_set.update(restored_fields)

    def _instantiate_generate_content_config(self, config_kwargs: dict[str, Any]) -> Any:
        return genai_types.GenerateContentConfig(**config_kwargs)

    def _build_generate_config(self, cached_content_name: str | None = None) -> genai_types.GenerateContentConfig:
        """Assemble GenerateContentConfig with explicit AFC disablement when tools exist."""

        config_data = getattr(self, "config", None) or {}
        resolved_response_schema = self._resolve_structured_output_schema(config_data)

        # ✅ thinking_level API 계열(Gemini 4 / Gemini 3) 감지
        model_lower = self.model.lower()
        model_key = model_lower.replace("models/", "").replace("tunedmodels/", "")
        uses_thinking_level_api = self._uses_thinking_level_api(self.model)
        # ✅ Flash 계열 판정 (Gemini 4 / Gemini 3 공통)
        is_gemini_3_flash = uses_thinking_level_api and "flash" in model_lower

        generation_config_dict: dict[str, Any] = {}
        sampling_parameters_deprecated = self._uses_sampling_parameter_deprecation(self.model)
        if sampling_parameters_deprecated:
            if any(config_data.get(name) is not None for name in ("temperature", "top_p", "top_k")):
                logger.info(
                    "[Gemini] Omitting deprecated sampling parameters for model=%s",
                    self.model,
                )
        else:
            temperature = config_data.get("temperature")
            if temperature is not None:
                generation_config_dict["temperature"] = temperature
            else:
                # Legacy Gemini models retain the historical provider default.
                generation_config_dict["temperature"] = 1.0

        max_tokens = self._resolve_max_tokens()
        if max_tokens is not None:
            generation_config_dict["max_output_tokens"] = max_tokens

        generation_config_obj = None
        if generation_config_dict:
            generation_model = getattr(genai_types, "GenerationConfig", None)
            if generation_model:
                generation_config_obj = generation_model(**generation_config_dict)

        reasoning_config = config_data.get("reasoning", {}) or {}
        thinking_config_dict: dict[str, Any] = {}
        effort = reasoning_config.get("effort")

        reasoning_toggle: bool | None = None
        if isinstance(reasoning_config.get("enabled"), bool):
            reasoning_toggle = reasoning_config.get("enabled")
        elif isinstance(reasoning_config.get("show_reasoning"), bool):
            reasoning_toggle = reasoning_config.get("show_reasoning")
        elif isinstance(config_data.get("show_reasoning"), bool):
            reasoning_toggle = config_data.get("show_reasoning")

        # show_reasoning/enabled는 UI 표출이 아니라 thinking 실행(비용) on/off 토글이다.
        if reasoning_toggle is False:
            effort = "none"
            logger.info("[Gemini] reasoning toggle OFF; forcing lowest supported reasoning mode")

        if effort:
            effort = self._normalize_reasoning_effort(
                effort,
                is_gemini_3_flash=is_gemini_3_flash,
            )
            # ✅ Gemini 4 / Gemini 3.0+: thinking_level (enum: LOW/MINIMAL/MEDIUM/HIGH[/XHIGH])
            # ✅ Gemini 2.5: thinking_budget (토큰 수)
            # 이미지 모델은 대부분 thinking_level 미지원이라 budget 경로를 쓴다.
            # 단, 문서가 thinking_level을 명시한 이미지 모델은 level 경로를 유지한다.
            use_thinking_level = uses_thinking_level_api and (
                model_key not in self.IMAGE_MODELS or model_key in self.THINKING_LEVEL_IMAGE_MODELS
            )

            if use_thinking_level:
                # Gemini 3.0 API: thinking_level 사용 (enum 타입 필요)
                # SDK 1.51.0+에서 types.ThinkingLevel enum 지원
                thinking_level_enum = getattr(genai_types, "ThinkingLevel", None)
                supported_levels = self._supported_thinking_levels(self.model)
                clamped_level = None

                if effort == "auto":
                    logger.info(
                        "[Gemini 3] Leaving thinking_level unset for dynamic default reasoning: model=%s",
                        self.model,
                    )
                else:
                    if effort == "none":
                        clamped_level = supported_levels[0]
                        logger.info(
                            "[Gemini 3] Full thinking disable is unsupported for %s; using lowest supported level=%s",
                            self.model,
                            clamped_level,
                        )
                    else:
                        clamped_level = clamp_level_to_supported(effort, supported_levels)

                sdk_level_name = clamped_level.upper() if clamped_level else ""

                if clamped_level and self._requires_thinking_level_api(model_key):
                    # Never substitute a budget or silently drop an explicit level on level-only models.
                    thinking_fields = getattr(getattr(genai_types, "ThinkingConfig", None), "model_fields", {})
                    generate_fields = getattr(genai_types.GenerateContentConfig, "model_fields", {})
                    if (
                        not thinking_level_enum
                        or getattr(thinking_level_enum, sdk_level_name, None) is None
                        or "thinking_level" not in thinking_fields
                        or "thinking_config" not in generate_fields
                    ):
                        raise ValueError(
                            f"{self.model} requires SDK thinking_level support for {clamped_level}; "
                            "thinking_budget fallback is unsupported. Upgrade google-genai."
                        )

                if clamped_level and thinking_level_enum:
                    level_name = sdk_level_name
                    thinking_level = getattr(thinking_level_enum, level_name, None)
                    if thinking_level is None:
                        fallback = "LOW" if not is_gemini_3_flash else "MEDIUM"
                        thinking_level = getattr(thinking_level_enum, fallback, thinking_level_enum.HIGH)
                    thinking_config_dict["thinking_level"] = thinking_level
                    logger.info(
                        "[Gemini 3] Using thinking_level=%s (requested=%s, clamped=%s, model=%s)",
                        level_name,
                        effort,
                        clamped_level,
                        self.model,
                    )
                elif clamped_level:
                    # SDK 버전이 낮아 thinking_level 미지원 시 thinking_budget fallback
                    logger.warning(
                        "[Gemini 3] ThinkingLevel enum not found in google-genai SDK. "
                        "Please upgrade to SDK 1.51.0+ for Gemini 3 support. "
                        "Falling back to thinking_budget for now."
                    )
                    thinking_config_dict["thinking_budget"] = resolve_budget_from_effort(
                        clamped_level,
                        min_budget=0,
                        max_budget=32768,
                        dynamic_allowed=True,
                        zero_allowed=True,
                        default_effort="medium",
                    )
            else:
                # Gemini 2.5 API: thinking_budget 사용 (하위 호환)
                min_budget, max_budget, zero_allowed = self._gemini25_thinking_budget_contract(self.model)
                budget = resolve_budget_from_effort(
                    effort,
                    min_budget=min_budget,
                    max_budget=max_budget,
                    dynamic_allowed=True,
                    zero_allowed=zero_allowed,
                    default_effort="medium",
                )
                thinking_config_dict["thinking_budget"] = budget
                logger.debug(f"[Gemini 2.5] Using thinking_budget={thinking_config_dict['thinking_budget']}")

        show_reasoning_flag = reasoning_toggle
        if show_reasoning_flag is None:
            if "show_reasoning" in reasoning_config:
                show_reasoning_flag = reasoning_config.get("show_reasoning")
            elif "show_reasoning" in config_data:
                show_reasoning_flag = config_data.get("show_reasoning")

        if show_reasoning_flag is True:
            thinking_config_dict["include_thoughts"] = True
        elif show_reasoning_flag is False and thinking_config_dict:
            thinking_config_dict["include_thoughts"] = False

        # ✅ FIX: Disable thinking config for non-thinking models (e.g. gemini-2.0-flash-lite)
        # Prevents "thinking is not supported by this model" 400 errors
        if thinking_config_dict and not self._is_thinking_model():
            logger.warning(
                f"[Gemini] Model '{self.model}' does not support thinking features. "
                f"Ignoring thinking config: {thinking_config_dict}"
            )
            thinking_config_dict = {}

        thinking_config_obj = None
        if thinking_config_dict:
            thinking_model = getattr(genai_types, "ThinkingConfig", None)
            if thinking_model:
                thinking_config_obj = thinking_model(**thinking_config_dict)

        # Structured Output 모드 여부
        is_structured_output_mode = bool(resolved_response_schema and self.supports_structured_output())

        native_tool_requests = self._extract_native_tool_requests()
        native_tools = self._build_tools()
        mixed_tool_context = bool(getattr(self, "_google_generate_content_mixed_tool_context", False))

        auto_func_calling_config = None
        # KAIT가 직접 실행을 관리하므로 도구가 있으면 항상 자동 실행 비활성화 (Native/UTCP 무관)
        # Why? 미래의 SDK 업데이트에서 일반 함수 선언에 대해서도 자동 실행을 시도할 가능성을 원천 차단
        allow_tools_in_this_request = self._allows_generate_content_tools(resolved_response_schema)
        if native_tools or (self.config.get("tools") and allow_tools_in_this_request):
            afc_cls = getattr(genai_types, "AutomaticFunctionCallingConfig", None)
            if afc_cls:
                auto_func_calling_config = afc_cls(disable=True)
            else:
                logger.warning(
                    "[Gemini] AutomaticFunctionCallingConfig not available in installed google-genai SDK; "
                    "automatic function calling will remain enabled."
                )

        # ✅ Tool Config Support
        # - function_calling_config: tool_choice alias handling
        # - retrieval_config.lat_lng: Google Maps grounding context
        tool_choice = config_data.get("tool_choice")
        tool_config_obj = None
        tool_config_cls = getattr(genai_types, "ToolConfig", None)
        tool_config_kwargs: dict[str, Any] = {}

        func_calling_config_cls = getattr(genai_types, "FunctionCallingConfig", None)
        if tool_choice:
            if func_calling_config_cls:
                mode = None
                allowed_function_names = None

                if isinstance(tool_choice, str):
                    if tool_choice == "auto":
                        mode = "AUTO"
                    elif tool_choice in ("none", "off"):
                        mode = "NONE"
                    elif tool_choice in ("any", "required", "forced"):
                        mode = "ANY"
                    elif tool_choice == "validated":
                        mode = "VALIDATED"
                elif isinstance(tool_choice, dict):
                    # {"type": "function", "function": {"name": "..."}}
                    if tool_choice.get("type") == "function":
                        mode = "ANY"
                        fn_name = tool_choice.get("function", {}).get("name")
                        if fn_name:
                            safe_fn_name = self._tool_name_map.get(fn_name, fn_name)
                            allowed_function_names = [safe_fn_name]
                    elif tool_choice.get("mode"):
                        mode = tool_choice.get("mode").upper()
                        raw_allowed_names = (
                            tool_choice.get("allowed_function_names") or tool_choice.get("allowedFunctionNames")
                        )
                        if isinstance(raw_allowed_names, str) and raw_allowed_names.strip():
                            raw_allowed_names = [raw_allowed_names.strip()]
                        if isinstance(raw_allowed_names, list):
                            normalized_names: list[str] = []
                            for raw_name in raw_allowed_names:
                                if not isinstance(raw_name, str):
                                    continue
                                stripped = raw_name.strip()
                                if not stripped:
                                    continue
                                normalized_names.append(self._tool_name_map.get(stripped, stripped))
                            if normalized_names:
                                allowed_function_names = normalized_names

                if mixed_tool_context and mode in (None, "AUTO"):
                    mode = "VALIDATED"
                    logger.info(
                        "[Gemini] generateContent mixed built-in+function tools require VALIDATED mode; overriding AUTO/default."
                    )

                if mode:
                    fc_kwargs = {"mode": mode}
                    if allowed_function_names:
                        fc_kwargs["allowed_function_names"] = allowed_function_names

                    tool_config_kwargs["function_calling_config"] = func_calling_config_cls(**fc_kwargs)
                    logger.debug(f"[Gemini] Applied ToolConfig with mode={mode}")

        if mixed_tool_context:
            include_field = "include_server_side_tool_invocations"
            if include_field in getattr(tool_config_cls, "model_fields", {}) or include_field in getattr(tool_config_cls, "__fields__", {}):
                tool_config_kwargs[include_field] = True
            if func_calling_config_cls and "function_calling_config" not in tool_config_kwargs:
                tool_config_kwargs["function_calling_config"] = func_calling_config_cls(mode="VALIDATED")

        google_maps_lat_lng = None
        if native_tool_requests.get("google_maps") and self._supports_google_maps():
            google_maps_lat_lng = self._resolve_google_maps_lat_lng(config_data)

        if google_maps_lat_lng:
            retrieval_config_cls = getattr(genai_types, "RetrievalConfig", None)
            lat_lng_cls = getattr(genai_types, "LatLng", None)
            if retrieval_config_cls is None or lat_lng_cls is None:
                logger.warning(
                    "[Gemini] RetrievalConfig/LatLng types are unavailable in current google-genai SDK; "
                    "skipping Google Maps retrieval_config."
                )
            else:
                tool_config_kwargs["retrieval_config"] = retrieval_config_cls(
                    lat_lng=lat_lng_cls(**google_maps_lat_lng)
                )

        if tool_config_cls and tool_config_kwargs:
            tool_config_obj = tool_config_cls(**tool_config_kwargs)

        config_model = genai_types.GenerateContentConfig
        model_fields = getattr(config_model, "model_fields", None) or getattr(config_model, "__fields__", {})

        def _find_field(*names: str) -> str | None:
            for name in names:
                if name in model_fields:
                    return name
            return None

        config_kwargs: dict[str, Any] = {}

        # media_resolution 파라미터 (Gemini 3.0+)
        # 이미지 분석 품질 제어: LOW(280토큰), MEDIUM(560토큰), HIGH(1120토큰)
        media_resolution = config_data.get("media_resolution")
        if media_resolution is None:
            media_resolution = config_data.get("mediaResolution")
        if media_resolution:
            resolution_field = _find_field("media_resolution", "mediaResolution")
            if resolution_field:
                normalized_resolution = normalize_google_media_resolution_level(
                    media_resolution,
                    allow_ultra_high=False,
                )
                if normalized_resolution:
                    config_kwargs[resolution_field] = normalized_resolution
                    logger.info(f"[Gemini] Using media_resolution: {normalized_resolution}")
                else:
                    logger.warning(f"[Gemini] Invalid media_resolution '{media_resolution}', ignoring")

        safety_settings = self._build_safety_settings(config_data)
        safety_field = _find_field("safety_settings", "safetySettings")
        if safety_settings:
            if safety_field:
                config_kwargs[safety_field] = safety_settings
                logger.info("[Gemini] Applying %d explicit safety setting(s)", len(safety_settings))

        generation_field = _find_field("generation_config", "generationConfig")
        if generation_field and generation_config_dict:
            if generation_config_obj is not None:
                config_kwargs[generation_field] = generation_config_obj
            else:
                config_kwargs[generation_field] = generation_config_dict
        else:
            for key, value in generation_config_dict.items():
                if key in model_fields:
                    config_kwargs[key] = value

        thinking_field = _find_field("thinking_config", "thinkingConfig")
        if thinking_field and thinking_config_dict:
            if thinking_config_obj is not None:
                config_kwargs[thinking_field] = thinking_config_obj
            else:
                config_kwargs[thinking_field] = thinking_config_dict

        tools_field = _find_field("tools")
        if tools_field and native_tools and allow_tools_in_this_request:
            config_kwargs[tools_field] = native_tools
        elif is_structured_output_mode and native_tools:
            logger.info(
                "[Gemini] Skipping tools in Structured Output mode for model '%s' (model does not support structured output with tools)",
                self.model,
            )

        # ✅ Context Caching (Explicit)
        cache_field = _find_field("cached_content", "cachedContent")
        if cache_field:
            if cached_content_name:
                config_kwargs[cache_field] = cached_content_name
                logger.info(f"[Gemini] Using explicit Context Caching: {cached_content_name}")
            elif config_data.get("cached_content"):
                # Pass through if already in config_data
                config_kwargs[cache_field] = config_data.get("cached_content")

        afc_field = _find_field("automatic_function_calling", "automaticFunctionCalling")
        if afc_field and auto_func_calling_config and allow_tools_in_this_request:
            config_kwargs[afc_field] = auto_func_calling_config

        tool_config_field = _find_field("tool_config", "toolConfig")
        if tool_config_field and tool_config_obj and allow_tools_in_this_request:
            config_kwargs[tool_config_field] = tool_config_obj

        # ✅ response_modalities 지원 (이미지 생성용)
        # manifest 값: "text", "image", "text_and_image"
        # API 값: ["TEXT"], ["IMAGE"], ["TEXT", "IMAGE"]
        response_modalities = config_data.get("response_modalities")
        if not response_modalities:
            if model_key in self.IMAGE_MODELS:
                response_modalities = "text_and_image"
                logger.info("[Gemini] Defaulting response_modalities to TEXT+IMAGE for image model")
        if response_modalities:
            modalities_field = _find_field("response_modalities", "responseModalities")
            if modalities_field:
                # manifest 값을 API 형식으로 변환
                modalities_map = {
                    "text": ["TEXT"],
                    "image": ["IMAGE"],
                    "text_and_image": ["TEXT", "IMAGE"],
                }
                api_modalities = modalities_map.get(response_modalities, response_modalities)
                # 이미 리스트면 그대로 사용
                if isinstance(response_modalities, list):
                    api_modalities = [str(m).upper() for m in response_modalities]
                config_kwargs[modalities_field] = api_modalities
                logger.info(f"[Gemini] Using response_modalities: {api_modalities}")

        # ✅ image_config 지원 (이미지 생성 모델용)
        # image_aspect_ratio: "1:1", "16:9", "9:16" 등
        image_aspect_ratio = config_data.get("image_aspect_ratio")
        image_size = config_data.get("image_size") or config_data.get("image_resolution")
        if image_aspect_ratio or image_size:
            image_config_cls = getattr(genai_types, "ImageGenerationConfig", None)
            if image_config_cls is None:
                image_config_cls = getattr(genai_types, "ImageConfig", None)

            if image_config_cls:
                image_kwargs: dict[str, Any] = {}
                if image_aspect_ratio:
                    image_kwargs["aspect_ratio"] = image_aspect_ratio
                if image_size:
                    if isinstance(image_size, str):
                        image_size = image_size.upper()
                    image_kwargs["image_size"] = image_size
                image_config_obj = image_config_cls(**image_kwargs)
                image_config_field = _find_field(
                    "image_generation_config", "imageGenerationConfig", "image_config", "imageConfig"
                )
                if image_config_field:
                    config_kwargs[image_config_field] = image_config_obj
                    logger.info(
                        "[Gemini] Using image_config: aspect_ratio=%s, image_size=%s",
                        image_aspect_ratio,
                        image_size,
                    )
                else:
                    raise TypeError("GenerateContentConfig must support image configuration fields for image models")

        # ✅ Structured Output 적용 (response_schema가 설정된 경우)
        if resolved_response_schema and self.supports_structured_output():
            response_mime_field = _find_field("response_mime_type", "responseMimeType")
            response_schema_field = _find_field(
                "response_json_schema",
                "responseJsonSchema",
                "response_schema",
                "responseSchema",
            )

            if response_mime_field:
                config_kwargs[response_mime_field] = "application/json"
            if response_schema_field:
                cleaned_schema = self._prepare_structured_output_schema(resolved_response_schema)
                config_kwargs[response_schema_field] = cleaned_schema

            logger.info("[Gemini] Structured Output enabled with schema")

        # ✅ Explicit Caching support
        cached_content = config_data.get("cached_content") or config_data.get("caching", {}).get("cached_content")
        if cached_content:
            cached_content_field = _find_field("cached_content", "cachedContent")
            if cached_content_field:
                config_kwargs[cached_content_field] = cached_content
                logger.debug(f"[Gemini] Using explicit CachedContent: {cached_content}")

        final_config = self._instantiate_generate_content_config(config_kwargs)
        if safety_settings:
            self._restore_model_field_alias(
                final_config,
                safety_settings,
                safety_field or "",
                "safety_settings",
                "safetySettings",
            )
        return final_config

    def get_prompt_tools_payload(self, messages: list[Any], *, streaming: bool = True) -> Any:
        # Tool conversion registers aliases and mixed-context diagnostics.
        # Keep both transports detached; never format media/create SDK caches.
        import copy

        projection = copy.copy(self)
        projection._tool_name_map = dict(self._tool_name_map)
        projection._reverse_tool_name_map = dict(self._reverse_tool_name_map)
        if projection._is_interaction_model():
            return projection._build_interactions_tools_payload()
        schema = projection._resolve_structured_output_schema(projection.config or {})
        if not projection._allows_generate_content_tools(schema):
            return None
        return projection._build_tools()

    def _allows_generate_content_tools(self, resolved_response_schema: Any) -> bool:
        return (not (resolved_response_schema and self.supports_structured_output())
                or self._supports_structured_output_with_tools(self.model))

    def _build_tools(self) -> list[Tool] | None:
        """
        프로세서 설정을 기반으로 Gemini 네이티브 도구 또는 UTCP 도구를 구성합니다.
        네이티브 도구 활성화 시 UTCP 도구보다 우선합니다.

        네이티브 도구 활성화 방법:
        1. config 플래그: use_google_search, use_code_execution, use_url_context, use_google_maps, file_search_store_names
        2. allowed_tools에 네이티브 타입 지정:
           grounding/google_search, code_execution, url_context, google_maps, file_search
           (LLMHandler가 {"type": "..."} 형식으로 tools 배열에 추가)
        """
        # Reset tool name maps per request to avoid stale mappings
        self._reset_tool_name_maps()
        configured_tools = self.config.get("tools") or []
        url_context_cls = getattr(genai_types, "UrlContext", None)
        google_maps_cls = getattr(genai_types, "GoogleMaps", None)
        file_search_cls = getattr(genai_types, "FileSearch", None)
        native_tool_requests = self._extract_native_tool_requests()

        # 1. 모든 네이티브 도구를 안전하게 수집
        native_tools = []
        has_grounding = bool(native_tool_requests["google_search"])
        has_code_execution = bool(native_tool_requests["code_execution"])
        has_url_context = bool(native_tool_requests["url_context"])
        has_google_maps = bool(native_tool_requests["google_maps"])
        has_file_search = bool(native_tool_requests["file_search"])
        file_search_store_names = list(native_tool_requests["file_search_store_names"])
        file_search_metadata_filter = native_tool_requests.get("file_search_metadata_filter")

        if has_file_search and not self._supports_file_search():
            logger.warning("[Gemini] Model '%s' does not support File Search; skipping.", self.model)
            has_file_search = False

        if has_file_search and (has_grounding or has_code_execution or has_url_context or has_google_maps):
            logger.warning(
                "[Gemini] File Search cannot be combined with other Gemini built-in tools; prioritizing File Search only."
            )
            has_grounding = False
            has_code_execution = False
            has_url_context = False
            has_google_maps = False

        # 네이티브 도구 인스턴스 생성
        if has_grounding:
            try:
                native_tools.append(Tool(google_search=GoogleSearch()))
                logger.info("[Gemini] Native tool enabled: Google Search (grounding)")
            except Exception as e:
                logger.error(f"[Gemini] Failed to initialize GoogleSearch tool: {e}")

        if has_code_execution:
            try:
                native_tools.append(Tool(code_execution=ToolCodeExecution()))
                logger.info("[Gemini] Native tool enabled: Code Execution")
            except Exception as e:
                logger.error(f"[Gemini] Failed to initialize CodeExecution tool: {e}")

        if has_url_context:
            if url_context_cls is None:
                logger.warning("[Gemini] UrlContext type is unavailable in current google-genai SDK; skipping.")
            else:
                try:
                    native_tools.append(Tool(url_context=url_context_cls()))
                    logger.info("[Gemini] Native tool enabled: URL Context")
                except Exception as e:
                    logger.error(f"[Gemini] Failed to initialize UrlContext tool: {e}")

        if has_google_maps:
            if google_maps_cls is None:
                logger.warning("[Gemini] GoogleMaps type is unavailable in current google-genai SDK; skipping.")
            elif not self._supports_google_maps():
                logger.warning("[Gemini] Model '%s' does not support Google Maps grounding; skipping.", self.model)
            else:
                try:
                    google_maps_kwargs: dict[str, Any] = {}
                    if native_tool_requests["google_maps_enable_widget"]:
                        google_maps_kwargs["enable_widget"] = True
                    native_tools.append(Tool(google_maps=google_maps_cls(**google_maps_kwargs)))
                    logger.info("[Gemini] Native tool enabled: Google Maps")
                except Exception as e:
                    logger.error(f"[Gemini] Failed to initialize GoogleMaps tool: {e}")

        if has_file_search:
            if file_search_cls is None:
                logger.warning("[Gemini] FileSearch type is unavailable in current google-genai SDK; skipping.")
            else:
                try:
                    deduped_store_names = list(dict.fromkeys(file_search_store_names))
                    if not deduped_store_names:
                        logger.warning("[Gemini] File Search requested without store names; skipping.")
                    else:
                        kwargs: dict[str, Any] = {"file_search_store_names": deduped_store_names}
                        if file_search_metadata_filter:
                            kwargs["metadata_filter"] = file_search_metadata_filter
                        native_tools.append(Tool(file_search=file_search_cls(**kwargs)))
                        logger.info(
                            "[Gemini] Native tool enabled: File Search (stores=%s, metadata_filter=%s)",
                            ",".join(deduped_store_names),
                            file_search_metadata_filter or "",
                        )
                except Exception as e:
                    logger.error(f"[Gemini] Failed to initialize FileSearch tool: {e}")

        utcp_declarations = []
        if configured_tools:
            for tool in configured_tools:
                # 네이티브 도구 dict는 건너뛰기 (이미 위에서 처리됨)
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
                if declaration:
                    utcp_declarations.append(declaration)

        if native_tools and utcp_declarations:
            if self._is_gemini3_tool_combination_model(self.model):
                self._google_generate_content_mixed_tool_context = True
                logger.info(
                    "[Gemini] Combining %d built-in tool(s) with %d UTCP function declaration(s) via generateContent tool context circulation.",
                    len(native_tools),
                    len(utcp_declarations),
                )
                return native_tools + [Tool(function_declarations=utcp_declarations)]
            self._google_generate_content_mixed_tool_context = False
            logger.info(
                f"[Gemini] Prioritizing {len(native_tools)} native tool(s). UTCP tools will be ignored for this call."
            )
            return native_tools

        if native_tools:
            self._google_generate_content_mixed_tool_context = False
            logger.info(f"[Gemini] Using {len(native_tools)} native tool(s).")
            return native_tools

        if utcp_declarations:
            self._google_generate_content_mixed_tool_context = False
            logger.info(f"[Gemini] Using {len(utcp_declarations)} UTCP tool(s).")
            return [Tool(function_declarations=utcp_declarations)]

        # 3. 아무 도구도 없으면 None 반환
        self._google_generate_content_mixed_tool_context = False
        return None

    def _reset_tool_name_maps(self) -> None:
        self._tool_name_map = {}
        self._reverse_tool_name_map = {}

    def _sanitize_tool_name(self, name: str) -> str:
        if not name:
            return "tool"
        sanitized = re.sub(r"[^A-Za-z0-9_]", "_", name)
        if not sanitized or not re.match(r"^[A-Za-z_]", sanitized):
            sanitized = f"tool_{sanitized}"
        if len(sanitized) > 64:
            sanitized = sanitized[:64]
        return sanitized

    def _register_tool_name(self, original_name: str) -> str:
        if not original_name:
            original_name = "tool"

        existing = self._tool_name_map.get(original_name)
        if existing:
            return existing

        base = self._sanitize_tool_name(original_name)
        candidate = base
        suffix = 1
        while candidate in self._reverse_tool_name_map and self._reverse_tool_name_map[candidate] != original_name:
            suffix += 1
            trim_len = max(1, 64 - len(f"_{suffix}"))
            candidate = f"{base[:trim_len]}_{suffix}"

        self._tool_name_map[original_name] = candidate
        self._reverse_tool_name_map[candidate] = original_name

        if candidate != original_name:
            logger.info(f"[Gemini] Tool name sanitized: '{original_name}' -> '{candidate}'")

        return candidate

    def _resolve_tool_name(self, name: str) -> str:
        return self._reverse_tool_name_map.get(name, name)

    @staticmethod
    def _extract_google_function_call_id(function_call: Any) -> str | None:
        for field_name in ("id", "call_id", "tool_use_id"):
            value = getattr(function_call, field_name, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(function_call, dict):
                dict_value = function_call.get(field_name)
                if isinstance(dict_value, str) and dict_value.strip():
                    return dict_value.strip()
        return None

    def _convert_function_call(self, function_call: Any, index: int = 0) -> dict[str, Any]:
        name = getattr(function_call, "name", "")
        safe_name = name or "tool"
        resolved_name = self._resolve_tool_name(safe_name)
        arguments = getattr(function_call, "args", None)
        if arguments is None and hasattr(function_call, "arguments"):
            arguments = function_call.arguments

        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {"raw": arguments}
        elif arguments is None:
            arguments = {}

        existing_call_id = self._extract_google_function_call_id(function_call)

        # Stream 단위 nonce + 전역 단조증가 sequence 조합으로 ID를 안정화한다.
        # - chunk 경계와 무관하게 같은 스트림에서 항상 유일
        # - 다른 재귀/턴에서는 nonce가 달라 충돌 방지
        if existing_call_id:
            call_id = existing_call_id
        else:
            stream_nonce = getattr(self, "_stream_call_nonce", None)
            if stream_nonce:
                stream_seq = self._next_stream_tool_call_sequence()
                call_id = f"call_{safe_name}_{stream_nonce}_{stream_seq}"
            else:
                # Non-stream fallback: 충돌 방지를 위해 시간 기반 suffix 사용
                import time

                timestamp = int(time.time() * 1000)
                call_id = f"call_{safe_name}_{index}_{timestamp}"

        return {
            "id": call_id,
            "name": safe_name,
            "original_name": resolved_name,
            "args": arguments,
        }

    def _convert_utcp_to_native(self, tool: Any) -> genai_types.FunctionDeclaration | None:
        # 공통 정규화 메서드 사용
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return None

        # UTCP inputs에서 properties와 required 추출
        inputs = utcp_tool.get("inputs", {})

        # ✅ Extract definitions for $ref resolution
        # Check both inputs level and root level (Pydantic/LangGraph can put $defs in either)
        defs = (
            inputs.get("$defs")
            or inputs.get("definitions")
            or utcp_tool.get("$defs")
            or utcp_tool.get("definitions")
            or {}
        )

        properties = inputs.get("properties", {})
        if not isinstance(properties, dict):
            properties = {}
        required = inputs.get("required", []) or []
        if not isinstance(required, list):
            required = []
        required = [name for name in required if name in properties]

        original_name = utcp_tool.get("name", "")
        safe_name = self._register_tool_name(original_name)

        # Gemini FunctionDeclaration 형식으로 변환
        schema_kwargs: dict[str, Any] = {
            "type": getattr(getattr(genai_types, "Type", None), "OBJECT", "OBJECT"),
            "properties": {name: self._create_schema(prop, defs) for name, prop in properties.items()},
            "required": required or None,
        }

        additional_properties = inputs.get("additionalProperties")
        if isinstance(additional_properties, bool):
            schema_kwargs["additionalProperties"] = additional_properties
        elif isinstance(additional_properties, dict):
            schema_kwargs["additionalProperties"] = self._create_schema(additional_properties, defs)

        schema = genai_types.Schema(**schema_kwargs)
        if "additionalProperties" in schema_kwargs:
            self._restore_model_field_alias(
                schema,
                schema_kwargs["additionalProperties"],
                "additionalProperties",
                "additional_properties",
            )

        return genai_types.FunctionDeclaration(
            name=safe_name,
            description=utcp_tool.get("description", ""),
            parameters=schema,
        )

    def _create_schema(self, prop_def: dict[str, Any], defs: dict[str, Any] = None) -> genai_types.Schema:
        """
        JSON Schema를 Gemini Schema로 변환.

        MCP 도구는 종종 anyOf, oneOf, allOf, $ref 등 복잡한 스키마를 사용하는데,
        Gemini는 이를 지원하지 않음. 이런 경우 변환 로직을 통해 호환성 확보.
        """
        schema_dict = convert_json_schema_to_gemini_schema(prop_def, defs, uppercase_types=True)
        return genai_types.Schema(**schema_dict)

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        _, tool_calls, _, _ = self._extract_response_content(response)
        if tool_calls:
            return tool_calls[0]
        return None
