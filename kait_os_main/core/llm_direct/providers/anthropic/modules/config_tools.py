"""Anthropic provider config/tool helpers (logic-preserving extraction)."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.utils.json_utils import clone_json_value

from ...common import extract_base_url_from_provider_config
from ....message import Message
from kait_os_main.core.llm_direct.utils import resolve_budget_from_effort
from .computer_tool import normalize_anthropic_computer_tool_definition
logger = logging.getLogger(__name__)


class AnthropicProviderConfigToolsMixin:
    ANTHROPIC_TOOL_SEARCH_TOOL_TYPE_REGEX: str = "tool_search_tool_regex_20251119"
    ANTHROPIC_TOOL_SEARCH_TOOL_TYPE_BM25: str = "tool_search_tool_bm25_20251119"
    ANTHROPIC_TOOL_SEARCH_TOOL_NAME_REGEX: str = "tool_search_tool_regex"
    ANTHROPIC_TOOL_SEARCH_TOOL_NAME_BM25: str = "tool_search_tool_bm25"
    CLAUDE_THINKING_MIN_BUDGET: int = 1024
    CLAUDE_THINKING_MAX_BUDGET: int = 128000
    ANTHROPIC_WEB_SEARCH_TOOL_TYPE: str = "web_search_20260209"
    ANTHROPIC_WEB_FETCH_TOOL_TYPE: str = "web_fetch_20260209"
    ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST: str = "code_execution_20260120"
    ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LEGACY: str = "code_execution_20250825"
    ANTHROPIC_MEMORY_TOOL_TYPE: str = "memory_20250818"
    ANTHROPIC_BASH_TOOL_TYPE: str = "bash_20250124"
    ANTHROPIC_TEXT_EDITOR_TOOL_TYPE_LATEST: str = "text_editor_20250728"
    ANTHROPIC_TEXT_EDITOR_TOOL_TYPE_LEGACY: str = "text_editor_20250124"
    ANTHROPIC_TEXT_EDITOR_TOOL_NAME_LATEST: str = "str_replace_based_edit_tool"
    ANTHROPIC_TEXT_EDITOR_TOOL_NAME_LEGACY: str = "str_replace_editor"
    ANTHROPIC_COMPUTER_TOOL_TYPE_LATEST: str = "computer_20251124"
    ANTHROPIC_COMPUTER_TOOL_TYPE_LEGACY: str = "computer_20250124"
    _ANTHROPIC_TEXT_EDITOR_TOOL_LEGACY_PREFIXES: tuple[str, ...] = ("claude-3-7-sonnet",)
    _ANTHROPIC_COMPUTER_TOOL_LATEST_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-opus-4-5",
    )
    _ANTHROPIC_CODE_EXECUTION_TOOL_LATEST_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-opus-4-5",
        "claude-sonnet-4-5",
    )
    _ANTHROPIC_TOOL_SEARCH_VARIANT_ALIASES: dict[str, str] = {
        "regex": "regex",
        "tool_search_tool_regex": "regex",
        "tool_search_tool_regex_20251119": "regex",
        "bm25": "bm25",
        "tool_search_tool_bm25": "bm25",
        "tool_search_tool_bm25_20251119": "bm25",
    }
    _NATIVE_TOOL_NAME_MAP: dict[str, str] = {
        "web_search": "web_search",
        "web_fetch": "web_fetch",
        "code_execution": "code_execution",
        "tool_search_tool_regex": "tool_search",
        "tool_search_tool_bm25": "tool_search",
        "text_editor_code_execution": "code_execution",
        "bash_code_execution": "code_execution",
    }
    # Prompt caching is ON by default. These tokens let an operator explicitly
    # opt out (caching.enabled=false, cache_control=false/"none",
    # prompt_cache_retention="none"/"off"). There is no cost reason to leave the
    # cacheable prefix (system + tools + history) uncached, so absence of any
    # caching key means "cache", not "don't cache".
    _CACHE_DISABLE_TOKENS: frozenset[str] = frozenset(
        {"none", "off", "disabled", "disable", "false", "no", "0"}
    )

    @staticmethod
    def _coerce_bool_flag(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "on"}:
                return True
            if normalized in {"false", "0", "no", "off"}:
                return False
        return None

    def _reset_tool_name_maps(self) -> None:
        self._tool_name_map = {}
        self._reverse_tool_name_map = {}

    @staticmethod
    def _normalize_string_list(raw_values: Any) -> list[str]:
        if isinstance(raw_values, str):
            values = [raw_values]
        elif isinstance(raw_values, list):
            values = raw_values
        else:
            return []

        normalized: list[str] = []
        seen: set[str] = set()
        for raw_value in values:
            if not isinstance(raw_value, str):
                continue
            value = raw_value.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            normalized.append(value)
        return normalized

    def _normalize_allowed_callers(self, raw_values: Any) -> list[str]:
        normalized_callers: list[str] = []
        seen_allowed_callers: set[str] = set()
        for raw_caller in self._normalize_string_list(raw_values):
            normalized_caller = raw_caller.lower()
            if normalized_caller in seen_allowed_callers:
                continue
            seen_allowed_callers.add(normalized_caller)
            normalized_callers.append(normalized_caller)
        return normalized_callers

    @staticmethod
    def _normalize_positive_int(raw_value: Any) -> int | None:
        if isinstance(raw_value, bool):
            return None
        if isinstance(raw_value, int) and raw_value > 0:
            return raw_value
        return None

    @staticmethod
    def _normalize_anthropic_domain_filters(raw_domains: Any) -> list[str]:
        if isinstance(raw_domains, str):
            raw_values = [raw_domains]
        elif isinstance(raw_domains, list):
            raw_values = raw_domains
        else:
            return []

        normalized_domains: list[str] = []
        seen: set[str] = set()

        for raw_value in raw_values:
            if not isinstance(raw_value, str):
                continue

            candidate = raw_value.strip()
            if not candidate:
                continue

            parsed = urlparse(candidate if "://" in candidate else f"https://{candidate}")
            host = (parsed.netloc or parsed.path or "").strip().lower()
            path = parsed.path if parsed.netloc else ""
            if not host:
                continue

            if not parsed.netloc and "/" in host:
                host, _, suffix = host.partition("/")
                path = f"/{suffix}" if suffix else ""

            host = host.rstrip(".")
            path = path.rstrip("/") if path not in {"", "/"} else ""
            normalized = f"{host}{path}"

            if not normalized or any(ch.isspace() for ch in normalized):
                raise ValueError(f"Anthropic web_search domain filter is invalid: {raw_value!r}")

            host_part = normalized.split("/", 1)[0]
            wildcard_count = normalized.count("*")
            if "*" in host_part or wildcard_count > 1:
                raise ValueError(
                    "Anthropic web_search domain filters allow at most one wildcard and only in the path portion."
                )
            if wildcard_count == 1:
                slash_index = normalized.find("/")
                wildcard_index = normalized.find("*")
                if slash_index == -1 or wildcard_index < slash_index:
                    raise ValueError(
                        "Anthropic web_search wildcard filters must appear after the domain portion."
                    )

            if normalized in seen:
                continue
            seen.add(normalized)
            normalized_domains.append(normalized)

        return normalized_domains

    @classmethod
    def _normalize_anthropic_user_location(cls, raw_location: Any) -> dict[str, Any] | None:
        if not isinstance(raw_location, dict):
            return None

        normalized: dict[str, Any] = {}
        location_type = raw_location.get("type")
        if isinstance(location_type, str) and location_type.strip():
            normalized["type"] = location_type.strip().lower()

        for key in ("city", "region", "country", "timezone"):
            value = raw_location.get(key)
            if isinstance(value, str) and value.strip():
                normalized[key] = value.strip()

        if not normalized:
            return None
        if "type" not in normalized:
            normalized["type"] = "approximate"
        return normalized

    def _build_web_search_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_web_search_config = processor_config.get("web_search")
        web_search_config = raw_web_search_config if isinstance(raw_web_search_config, dict) else {}

        enabled = self._coerce_bool_flag(web_search_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_web_search"))
        if enabled is None:
            enabled = bool(web_search_config)
        if not enabled:
            return None

        web_search_tool: dict[str, Any] = {
            "type": self.ANTHROPIC_WEB_SEARCH_TOOL_TYPE,
            "name": "web_search",
        }

        max_uses = web_search_config.get("max_uses", processor_config.get("web_search_max_uses"))
        if isinstance(max_uses, int) and not isinstance(max_uses, bool) and max_uses > 0:
            web_search_tool["max_uses"] = max_uses

        user_location = self._normalize_anthropic_user_location(
            web_search_config.get("user_location", processor_config.get("web_search_user_location"))
        )
        if user_location:
            web_search_tool["user_location"] = user_location

        raw_filters = web_search_config.get("filters")
        filters = raw_filters if isinstance(raw_filters, dict) else {}

        allowed_domains = self._normalize_anthropic_domain_filters(
            web_search_config.get(
                "allowed_domains",
                filters.get("allowed_domains", processor_config.get("web_search_allowed_domains")),
            )
        )
        blocked_domains = self._normalize_anthropic_domain_filters(
            web_search_config.get(
                "blocked_domains",
                filters.get("blocked_domains", processor_config.get("web_search_blocked_domains")),
            )
        )
        if allowed_domains and blocked_domains:
            raise ValueError("Anthropic web_search allowed_domains and blocked_domains cannot be set together.")
        if allowed_domains:
            web_search_tool["allowed_domains"] = allowed_domains
        if blocked_domains:
            web_search_tool["blocked_domains"] = blocked_domains

        allowed_callers = self._normalize_allowed_callers(
            web_search_config.get("allowed_callers", processor_config.get("web_search_allowed_callers"))
        )
        if allowed_callers:
            web_search_tool["allowed_callers"] = allowed_callers

        return web_search_tool

    def _normalize_tool_search_tool_definition(self, raw_config: Any) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        raw_variant = (
            raw_config.get("variant")
            or raw_config.get("mode")
            or raw_config.get("strategy")
            or raw_config.get("type")
            or "regex"
        )
        normalized_variant = self._ANTHROPIC_TOOL_SEARCH_VARIANT_ALIASES.get(str(raw_variant).strip().lower())
        if not normalized_variant:
            raise ValueError("Anthropic tool_search variant must be one of: regex, bm25.")

        if normalized_variant == "bm25":
            return {
                "type": self.ANTHROPIC_TOOL_SEARCH_TOOL_TYPE_BM25,
                "name": self.ANTHROPIC_TOOL_SEARCH_TOOL_NAME_BM25,
            }

        return {
            "type": self.ANTHROPIC_TOOL_SEARCH_TOOL_TYPE_REGEX,
            "name": self.ANTHROPIC_TOOL_SEARCH_TOOL_NAME_REGEX,
        }

    def _build_tool_search_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_tool_search_config = processor_config.get("tool_search")
        nested_tool_search_config = raw_tool_search_config if isinstance(raw_tool_search_config, dict) else {}
        flat_tool_search_config = processor_config.get("tool_search_config")
        legacy_tool_search_config = flat_tool_search_config if isinstance(flat_tool_search_config, dict) else {}

        enabled = self._coerce_bool_flag(nested_tool_search_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_tool_search"))
        if enabled is None:
            enabled = bool(nested_tool_search_config or legacy_tool_search_config)
        if not enabled:
            return None

        merged: dict[str, Any] = dict(legacy_tool_search_config)
        for key, value in nested_tool_search_config.items():
            if key == "enabled":
                continue
            merged[key] = value

        return self._normalize_tool_search_tool_definition(merged)

    def _resolve_computer_tool_type(self) -> str:
        model_name = str(getattr(self, "model", "") or "").strip().lower()
        if any(model_name.startswith(prefix) for prefix in self._ANTHROPIC_COMPUTER_TOOL_LATEST_PREFIXES):
            return self.ANTHROPIC_COMPUTER_TOOL_TYPE_LATEST
        return self.ANTHROPIC_COMPUTER_TOOL_TYPE_LEGACY

    def _resolve_code_execution_tool_type(self) -> str:
        model_name = str(getattr(self, "model", "") or "").strip().lower()
        if any(model_name.startswith(prefix) for prefix in self._ANTHROPIC_CODE_EXECUTION_TOOL_LATEST_PREFIXES):
            return self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST
        return self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LEGACY

    def _resolve_text_editor_tool_contract(self) -> tuple[str, str]:
        model_name = str(getattr(self, "model", "") or "").strip().lower()
        if any(model_name.startswith(prefix) for prefix in self._ANTHROPIC_TEXT_EDITOR_TOOL_LEGACY_PREFIXES):
            return (
                self.ANTHROPIC_TEXT_EDITOR_TOOL_TYPE_LEGACY,
                self.ANTHROPIC_TEXT_EDITOR_TOOL_NAME_LEGACY,
            )
        return (
            self.ANTHROPIC_TEXT_EDITOR_TOOL_TYPE_LATEST,
            self.ANTHROPIC_TEXT_EDITOR_TOOL_NAME_LATEST,
        )

    def _normalize_text_editor_tool_definition(self, raw_config: Any) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        tool_type, tool_name = self._resolve_text_editor_tool_contract()
        normalized: dict[str, Any] = {
            "type": tool_type,
            "name": tool_name,
        }

        raw_max_characters = raw_config.get("max_characters")
        if raw_max_characters is None:
            return normalized

        max_characters = self._normalize_positive_int(raw_max_characters)
        if max_characters is None:
            raise ValueError("Anthropic text editor max_characters must be a positive integer.")
        if tool_type != self.ANTHROPIC_TEXT_EDITOR_TOOL_TYPE_LATEST:
            raise ValueError(
                "Anthropic text editor max_characters requires text_editor_20250728-compatible models."
            )

        normalized["max_characters"] = max_characters
        return normalized

    def _build_text_editor_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_text_editor_config = processor_config.get("text_editor")
        nested_text_editor_config = raw_text_editor_config if isinstance(raw_text_editor_config, dict) else {}
        flat_text_editor_config = processor_config.get("text_editor_config")
        legacy_text_editor_config = flat_text_editor_config if isinstance(flat_text_editor_config, dict) else {}

        enabled = self._coerce_bool_flag(nested_text_editor_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_text_editor"))
        if enabled is None:
            enabled = bool(nested_text_editor_config or legacy_text_editor_config)
        if not enabled:
            return None

        merged: dict[str, Any] = dict(legacy_text_editor_config)
        for key, value in nested_text_editor_config.items():
            if key == "enabled":
                continue
            merged[key] = value

        return self._normalize_text_editor_tool_definition(merged)

    def _normalize_computer_tool_definition(self, raw_config: Any) -> dict[str, Any] | None:
        return normalize_anthropic_computer_tool_definition(
            raw_config,
            tool_type=self._resolve_computer_tool_type(),
            latest_tool_type=self.ANTHROPIC_COMPUTER_TOOL_TYPE_LATEST,
            coerce_bool_flag=self._coerce_bool_flag,
        )

    def _build_computer_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_computer_config = processor_config.get("computer")
        nested_computer_config = raw_computer_config if isinstance(raw_computer_config, dict) else {}
        flat_computer_config = processor_config.get("computer_config")
        legacy_computer_config = flat_computer_config if isinstance(flat_computer_config, dict) else {}

        enabled = self._coerce_bool_flag(nested_computer_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_computer"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_computer_use"))
        if enabled is None:
            enabled = bool(nested_computer_config or legacy_computer_config)
        if not enabled:
            return None

        merged: dict[str, Any] = dict(legacy_computer_config)
        for key, value in nested_computer_config.items():
            if key == "enabled":
                continue
            merged[key] = value

        return self._normalize_computer_tool_definition(merged)

    def _build_code_execution_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_code_execution_config = processor_config.get("code_execution")
        code_execution_config = raw_code_execution_config if isinstance(raw_code_execution_config, dict) else {}

        enabled = self._coerce_bool_flag(code_execution_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_code_execution"))
        if enabled is None:
            enabled = bool(code_execution_config)
        if not enabled:
            return None

        return {
            "type": self._resolve_code_execution_tool_type(),
            "name": "code_execution",
        }

    def _build_web_fetch_tool_from_config(self, processor_config: dict[str, Any]) -> dict[str, Any] | None:
        raw_web_fetch_config = processor_config.get("web_fetch")
        web_fetch_config = raw_web_fetch_config if isinstance(raw_web_fetch_config, dict) else {}

        enabled = self._coerce_bool_flag(web_fetch_config.get("enabled"))
        if enabled is None:
            enabled = self._coerce_bool_flag(processor_config.get("use_web_fetch"))
        if enabled is None:
            enabled = bool(web_fetch_config)
        if not enabled:
            return None

        web_fetch_tool: dict[str, Any] = {
            "type": self.ANTHROPIC_WEB_FETCH_TOOL_TYPE,
            "name": "web_fetch",
        }

        max_uses = web_fetch_config.get("max_uses", processor_config.get("web_fetch_max_uses"))
        if isinstance(max_uses, int) and not isinstance(max_uses, bool) and max_uses > 0:
            web_fetch_tool["max_uses"] = max_uses

        raw_filters = web_fetch_config.get("filters")
        filters = raw_filters if isinstance(raw_filters, dict) else {}

        allowed_domains = self._normalize_anthropic_domain_filters(
            web_fetch_config.get(
                "allowed_domains",
                filters.get("allowed_domains", processor_config.get("web_fetch_allowed_domains")),
            )
        )
        blocked_domains = self._normalize_anthropic_domain_filters(
            web_fetch_config.get(
                "blocked_domains",
                filters.get("blocked_domains", processor_config.get("web_fetch_blocked_domains")),
            )
        )
        if allowed_domains and blocked_domains:
            raise ValueError("Anthropic web_fetch allowed_domains and blocked_domains cannot be set together.")
        if allowed_domains:
            web_fetch_tool["allowed_domains"] = allowed_domains
        if blocked_domains:
            web_fetch_tool["blocked_domains"] = blocked_domains

        citations_config = web_fetch_config.get("citations")
        if not isinstance(citations_config, dict):
            raw_flat_citations = processor_config.get("web_fetch_citations")
            citations_config = raw_flat_citations if isinstance(raw_flat_citations, dict) else None

        citations_enabled = None
        if isinstance(citations_config, dict):
            citations_enabled = self._coerce_bool_flag(citations_config.get("enabled"))
        if citations_enabled is None:
            citations_enabled = self._coerce_bool_flag(processor_config.get("web_fetch_citations_enabled"))
        if citations_enabled is not None:
            web_fetch_tool["citations"] = {"enabled": citations_enabled}

        max_content_tokens = web_fetch_config.get(
            "max_content_tokens",
            processor_config.get("web_fetch_max_content_tokens"),
        )
        if isinstance(max_content_tokens, int) and not isinstance(max_content_tokens, bool) and max_content_tokens > 0:
            web_fetch_tool["max_content_tokens"] = max_content_tokens

        allowed_callers = self._normalize_allowed_callers(
            web_fetch_config.get("allowed_callers", processor_config.get("web_fetch_allowed_callers"))
        )
        if allowed_callers:
            web_fetch_tool["allowed_callers"] = allowed_callers

        return web_fetch_tool

    def _sanitize_tool_name(self, name: str) -> str:
        if not name:
            return "tool"
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
        if not sanitized:
            sanitized = "tool"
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
        return candidate

    def _resolve_tool_name(self, name: str) -> str:
        return self._reverse_tool_name_map.get(name, name)

    def _extract_base_url(self) -> str | None:
        return extract_base_url_from_provider_config(self.config)

    def _ensure_thinking_max_tokens(self, kwargs: dict[str, Any], thinking_payload: dict[str, Any]) -> None:
        budget_tokens = thinking_payload.get("budget_tokens")
        if not budget_tokens:
            return

        current_max_tokens = kwargs.get("max_tokens")
        if current_max_tokens is None or current_max_tokens <= budget_tokens:
            new_max_tokens = budget_tokens + 4096
            logger.warning(
                f"[Anthropic Provider] 'thinking' is enabled and max_tokens ({current_max_tokens}) "
                f"is not greater than budget_tokens ({budget_tokens}). Automatically adjusting max_tokens to {new_max_tokens}."
            )
            kwargs["max_tokens"] = new_max_tokens

    def _enforce_thinking_temperature(self, kwargs: dict[str, Any]) -> None:
        """Legacy budgeted thinking requires temperature=1."""
        thinking_payload = kwargs.get("thinking")
        if not isinstance(thinking_payload, dict) or thinking_payload.get("type") != "enabled":
            return

        current_temperature = kwargs.get("temperature")
        if current_temperature is None:
            return

        try:
            temp_value = float(current_temperature)
        except (TypeError, ValueError):
            temp_value = None

        if temp_value != 1.0:
            logger.warning(
                "[Anthropic Provider] thinking enabled requires temperature=1. "
                "Overriding temperature %s -> 1",
                current_temperature,
            )
            kwargs["temperature"] = 1

    def _resolve_reasoning_budget_tokens(self, effort: Any) -> int:
        """Resolve Claude budget from effort using CLIProxy-aligned SSOT conversion."""
        return resolve_budget_from_effort(
            effort,
            min_budget=self.CLAUDE_THINKING_MIN_BUDGET,
            max_budget=self.CLAUDE_THINKING_MAX_BUDGET,
            dynamic_allowed=False,
            zero_allowed=True,
            default_effort="medium",
        )

    def _build_tool_choice(self, tool_choice_config: Any, tools: list[dict[str, Any]] | None) -> dict[str, Any] | None:
        """
        Anthropic API tool_choice 변환.

        Supported:
        - "auto" / "any" / "none" / "required"(alias to any)
        - {"type":"tool"|"function", "name"|{"function":{"name"}}}
        """
        if not tool_choice_config:
            return None

        if isinstance(tool_choice_config, str):
            mode = tool_choice_config.strip().lower()
            if mode == "required":
                mode = "any"
            if mode in {"auto", "any", "none"}:
                return {"type": mode}
            logger.warning("[Anthropic] Invalid tool_choice string '%s'; fallback to auto", tool_choice_config)
            return {"type": "auto"}

        if not isinstance(tool_choice_config, dict):
            logger.warning("[Anthropic] Unrecognized tool_choice type: %s", type(tool_choice_config))
            return {"type": "auto"}

        choice_type = str(tool_choice_config.get("type") or "").strip().lower()
        if choice_type == "required":
            return {"type": "any"}
        if choice_type in {"auto", "any", "none"}:
            return {"type": choice_type}

        if choice_type in {"tool", "function"}:
            raw_name = tool_choice_config.get("name")
            if not raw_name and isinstance(tool_choice_config.get("function"), dict):
                raw_name = tool_choice_config["function"].get("name")
            if not raw_name:
                logger.warning("[Anthropic] tool_choice type=%s but name missing; fallback to auto", choice_type)
                return {"type": "auto"}

            safe_name = self._tool_name_map.get(str(raw_name)) or self._register_tool_name(str(raw_name))
            # Optional guard: if tools are provided, keep the exact configured name only when known.
            if tools:
                known_names = {t.get("name") for t in tools if isinstance(t, dict) and t.get("name")}
                if safe_name not in known_names and str(raw_name) in known_names:
                    safe_name = str(raw_name)
            return {"type": "tool", "name": safe_name}

        logger.warning("[Anthropic] Unrecognized tool_choice payload: %s", tool_choice_config)
        return {"type": "auto"}

    def _normalize_native_tool_name(self, tool_name: Any) -> str | None:
        """Stream 이벤트의 native 도구명을 표준 이름으로 정규화합니다."""
        if not isinstance(tool_name, str):
            return None
        normalized = tool_name.strip().lower()
        if not normalized:
            return None
        return self._NATIVE_TOOL_NAME_MAP.get(normalized)

    def _serialize_assistant_content_blocks(self, content_blocks: Any) -> list[dict[str, Any]]:
        """
        Convert Anthropic response content blocks to API-replayable dict blocks.

        Used to preserve thinking/redacted_thinking/tool_use blocks exactly enough
        for the next turn (tool_result continuation) without lossy flattening.
        """
        if not content_blocks:
            return []

        serialized: list[dict[str, Any]] = []
        for block in content_blocks:
            payload: dict[str, Any]
            if isinstance(block, dict):
                payload = dict(block)
            elif hasattr(block, "model_dump"):
                payload = block.model_dump(exclude_none=True)
            elif hasattr(block, "to_dict"):
                payload = block.to_dict()
            else:
                payload = {}

            block_type = payload.get("type") or getattr(block, "type", None)
            if not block_type:
                continue
            payload["type"] = block_type

            if block_type == "text":
                text_value = payload.get("text")
                if text_value is None:
                    text_value = getattr(block, "text", None)
                citations = payload.get("citations")
                if citations is None:
                    citations = getattr(block, "citations", None)
                payload = {"type": "text", "text": text_value or ""}
                if citations:
                    payload["citations"] = citations

            elif block_type == "thinking":
                thinking_value = (
                    payload.get("thinking")
                    or payload.get("text")
                    or getattr(block, "thinking", None)
                    or getattr(block, "text", None)
                )
                signature = payload.get("signature") or getattr(block, "signature", None)
                payload.pop("text", None)
                payload["thinking"] = thinking_value or ""
                payload["provider"] = "anthropic"
                if signature:
                    payload["signature"] = signature

            elif block_type == "redacted_thinking":
                payload["provider"] = "anthropic"
                signature = payload.get("signature") or getattr(block, "signature", None)
                if signature:
                    payload["signature"] = signature

            elif block_type == "tool_use":
                tool_id = payload.get("id") or payload.get("tool_use_id") or getattr(block, "id", None)
                tool_name = payload.get("name") or getattr(block, "name", None) or ""
                tool_input = payload.get("input")
                if tool_input is None:
                    tool_input = payload.get("args")
                if tool_input is None:
                    tool_input = getattr(block, "input", None)
                if tool_input is None:
                    tool_input = {}
                caller = payload.get("caller")
                if caller is None:
                    caller = getattr(block, "caller", None)
                if hasattr(caller, "model_dump"):
                    caller = caller.model_dump(exclude_none=True)
                elif hasattr(caller, "__dict__"):
                    caller = dict(vars(caller))
                elif not isinstance(caller, dict):
                    caller = None
                payload = {
                    "type": "tool_use",
                    "id": tool_id,
                    "name": tool_name,
                    "input": tool_input if isinstance(tool_input, dict) else {},
                }
                if isinstance(caller, dict) and caller:
                    payload["caller"] = caller

            cleaned = {k: v for k, v in payload.items() if v is not None}
            serialized.append(cleaned)

        return serialized

    @staticmethod
    def _extract_reasoning_text_from_assistant_blocks(blocks: list[dict[str, Any]]) -> str | None:
        thought_parts: list[str] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "thinking":
                continue
            thought_text = block.get("thinking") or block.get("text")
            if isinstance(thought_text, str) and thought_text:
                thought_parts.append(thought_text)
        if not thought_parts:
            return None
        return "\n".join(thought_parts)

    def _extract_tool_calls_from_assistant_blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        tool_calls: list[dict[str, Any]] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "tool_use":
                continue
            safe_name = block.get("name") or ""
            if not safe_name:
                continue
            original_name = self._resolve_tool_name(safe_name)
            tool_call = {
                "id": block.get("id"),
                "tool_use_id": block.get("id"),
                "name": safe_name,
                "original_name": original_name,
                "args": block.get("input", {}),
            }
            caller = block.get("caller")
            if isinstance(caller, dict) and caller:
                tool_call["caller"] = caller
            tool_calls.append(tool_call)
        return tool_calls or None

    def _extract_thinking_text(self, chunk: Any) -> str | None:
        """Return the thinking text payload from a streaming chunk."""
        if chunk is None:
            return None

        # Anthropic SDK exposes thinking text either directly or via delta
        text_candidate = getattr(chunk, "thinking", None)
        if isinstance(text_candidate, str) and text_candidate.strip():
            return text_candidate.strip()

        delta = getattr(chunk, "delta", None)
        if delta is None:
            delta = getattr(chunk, "thinking_delta", None)

        if delta is None:
            return None

        if isinstance(delta, str):
            return delta.strip() or None

        if hasattr(delta, "text"):
            text_value = delta.text
            return text_value.strip() if isinstance(text_value, str) else None

        if hasattr(delta, "thinking"):
            thinking_value = delta.thinking
            return thinking_value.strip() if isinstance(thinking_value, str) else None

        if isinstance(delta, dict):
            text_value = delta.get("text")
            if isinstance(text_value, str) and text_value.strip():
                return text_value.strip()
            thinking_value = delta.get("thinking")
            if isinstance(thinking_value, str) and thinking_value.strip():
                return thinking_value.strip()

        return None

    @staticmethod
    def _normalize_cache_control(raw_cache_control: Any) -> dict[str, Any] | None:
        if raw_cache_control is None:
            return None
        if not isinstance(raw_cache_control, dict):
            raise ValueError("Anthropic cache_control must be a raw object when provided.")

        cache_type = str(raw_cache_control.get("type") or "").strip().lower()
        if cache_type != "ephemeral":
            raise ValueError("Anthropic cache_control.type must be 'ephemeral'.")

        normalized: dict[str, Any] = {"type": "ephemeral"}
        raw_ttl = raw_cache_control.get("ttl")
        if raw_ttl is None:
            return normalized

        ttl = str(raw_ttl).strip().lower()
        if not ttl:
            return normalized
        if ttl in {"5m", "300s"}:
            return normalized
        if ttl != "1h":
            raise ValueError("Anthropic cache_control.ttl must be omitted or '1h'.")

        normalized["ttl"] = "1h"
        return normalized

    def _prompt_caching_opted_out(self, processor_config: dict[str, Any]) -> bool:
        """True only when the operator has explicitly disabled prompt caching.

        Prompt caching is on by default; this returns True for the explicit
        opt-out signals (caching.enabled=false, cache_control=false/"none",
        prompt_cache_retention="none"/"off").
        """
        for source in (processor_config, self.config):
            if not isinstance(source, dict):
                continue

            caching_config = source.get("caching")
            if isinstance(caching_config, dict) and "enabled" in caching_config:
                if self._coerce_bool_flag(caching_config.get("enabled")) is False:
                    return True

            retention = source.get("prompt_cache_retention")
            if isinstance(retention, str) and retention.strip().lower() in self._CACHE_DISABLE_TOKENS:
                return True

            raw_cache_control = source.get("cache_control")
            if raw_cache_control is False:
                return True
            if isinstance(raw_cache_control, str) and raw_cache_control.strip().lower() in self._CACHE_DISABLE_TOKENS:
                return True

        return False

    def _resolve_request_cache_control(self) -> dict[str, Any] | None:
        processor_config = self.config.get("config", self.config)
        if not isinstance(processor_config, dict):
            processor_config = {}

        # Automatic prompt caching is enabled by default. Every Anthropic model
        # in the manifest supports prompt_caching, and the cacheable prefix
        # (system prompt + tool definitions + accumulated history) is billed at
        # ~0.1x on a cache read vs 1x uncached, so there is no cost reason to
        # leave it off. Only an explicit operator opt-out disables it.
        if self._prompt_caching_opted_out(processor_config):
            return None

        raw_cache_control_candidates = (
            processor_config.get("cache_control"),
            self.config.get("cache_control"),
        )
        for raw_cache_control in raw_cache_control_candidates:
            normalized = self._normalize_cache_control(raw_cache_control)
            if normalized:
                return normalized

        retention = processor_config.get("prompt_cache_retention", self.config.get("prompt_cache_retention"))
        if isinstance(retention, str):
            normalized_retention = retention.strip().lower()
            if normalized_retention == "1h":
                return {"type": "ephemeral", "ttl": "1h"}
            if normalized_retention in {"5m", "in_memory", "in-memory"}:
                return {"type": "ephemeral"}

        # Default: automatic 5-minute ephemeral prompt caching (top-level
        # cache_control auto-places the breakpoint on the last cacheable block).
        return {"type": "ephemeral"}

    def _apply_system_caching(self, system_msgs: list[str]) -> list[dict[str, Any]]:
        """시스템 메시지를 Anthropic text block으로 정규화"""
        if not system_msgs:
            return []

        full_text = "\n\n".join(system_msgs)
        return [{"type": ContentPartType.TEXT.value, "text": full_text}]

    def _build_native_tools_from_config(self) -> list[dict[str, Any]]:
        """
        Config flags에서 Native Tools 빌드

        Native Tools 활성화 방법:
        - use_web_search: true 또는 web_search.enabled: true → web_search 도구 추가
        - web_search.{max_uses,user_location,allowed_domains,blocked_domains,allowed_callers} 지원
        - use_tool_search: true 또는 tool_search.enabled: true → tool_search 도구 추가
        - tool_search.variant=regex|bm25 (default: regex)
        - use_computer/use_computer_use: true 또는 computer.enabled: true → computer 도구 추가
        - computer.{display_width_px,display_height_px,display_number,enable_zoom} 지원
        - use_text_editor: true 또는 text_editor.enabled: true → text editor 도구 추가
        - text_editor.max_characters는 text_editor_20250728-compatible 모델에서만 지원
        - use_memory: true 또는 memory.enabled: true → memory 도구 추가
        - use_bash: true 또는 bash.enabled: true → bash 도구 추가
        - use_code_execution: true 또는 code_execution.enabled: true → code_execution 도구 추가
        - code_execution은 Claude 4.6 / 4.5에서 code_execution_20260120, 이전 지원 Claude 4에서는 code_execution_20250825 사용
        - use_web_fetch: true 또는 web_fetch.enabled: true → web_fetch 도구 추가
        - web_fetch.{max_uses,allowed_domains,blocked_domains,citations,max_content_tokens,allowed_callers} 지원

        Returns:
            List[Dict]: Anthropic native tool 객체들
        """
        native_tools = []

        # Config 플래그 확인 (CRUD에서 flattening됨)
        processor_config = self.config.get("config", self.config)

        web_search_tool = self._build_web_search_tool_from_config(processor_config)
        if web_search_tool:
            native_tools.append(web_search_tool)
            logger.info("[Anthropic] Native tool enabled: web_search")

        tool_search_tool = self._build_tool_search_tool_from_config(processor_config)
        if tool_search_tool:
            native_tools.append(tool_search_tool)
            logger.info("[Anthropic] Native tool enabled: tool_search")

        computer_tool = self._build_computer_tool_from_config(processor_config)
        if computer_tool:
            native_tools.append(computer_tool)
            logger.info("[Anthropic] Native tool enabled: computer")

        text_editor_tool = self._build_text_editor_tool_from_config(processor_config)
        if text_editor_tool:
            native_tools.append(text_editor_tool)
            logger.info("[Anthropic] Native tool enabled: text_editor")

        raw_memory_config = processor_config.get("memory")
        memory_config = raw_memory_config if isinstance(raw_memory_config, dict) else {}
        memory_enabled = self._coerce_bool_flag(memory_config.get("enabled"))
        if memory_enabled is None:
            memory_enabled = self._coerce_bool_flag(processor_config.get("use_memory"))
        if memory_enabled is None:
            memory_enabled = bool(memory_config)
        if memory_enabled:
            native_tools.append({"type": self.ANTHROPIC_MEMORY_TOOL_TYPE, "name": "memory"})
            logger.info("[Anthropic] Native tool enabled: memory")

        raw_bash_config = processor_config.get("bash")
        bash_config = raw_bash_config if isinstance(raw_bash_config, dict) else {}
        bash_enabled = self._coerce_bool_flag(bash_config.get("enabled"))
        if bash_enabled is None:
            bash_enabled = self._coerce_bool_flag(processor_config.get("use_bash"))
        if bash_enabled is None:
            bash_enabled = bool(bash_config)
        if bash_enabled:
            native_tools.append({"type": self.ANTHROPIC_BASH_TOOL_TYPE, "name": "bash"})
            logger.info("[Anthropic] Native tool enabled: bash")

        code_execution_tool = self._build_code_execution_tool_from_config(processor_config)
        if code_execution_tool:
            native_tools.append(code_execution_tool)
            logger.info("[Anthropic] Native tool enabled: code_execution")

        web_fetch_tool = self._build_web_fetch_tool_from_config(processor_config)
        if web_fetch_tool:
            native_tools.append(web_fetch_tool)
            logger.info("[Anthropic] Native tool enabled: web_fetch")

        if native_tools:
            logger.info(f"[Anthropic] Built {len(native_tools)} native tools from config flags")

        # Subagent worker turns: immutable capability predicate on the compiled
        # native tools (canonical identities), after every resolver above.
        from kait_os_main.core.agents.worker_adapter import filter_worker_native_tools

        return filter_worker_native_tools(self.config, native_tools)

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        """UTCP 도구를 Anthropic 형식으로 변환"""
        # 공통 정규화 메서드 사용
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return {}

        original_name = utcp_tool.get("name", "")
        safe_name = self._register_tool_name(original_name)

        # Anthropic 형식으로 변환
        converted = {
            "name": safe_name,
            "description": utcp_tool.get("description", ""),
            "input_schema": utcp_tool.get("inputs", {"type": "object", "properties": {}, "required": []}),
        }
        input_examples_value = getattr(tool, "input_examples", None)
        if input_examples_value is None and isinstance(tool, dict):
            input_examples_value = tool.get("input_examples")
        if input_examples_value is None:
            input_examples_value = utcp_tool.get("input_examples")
        if isinstance(input_examples_value, list):
            converted["input_examples"] = clone_json_value(input_examples_value)
        strict_value = getattr(tool, "strict", None)
        if strict_value is None and isinstance(tool, dict):
            strict_value = tool.get("strict")
        strict_flag = self._coerce_bool_flag(strict_value)
        if strict_flag is None:
            strict_flag = self._coerce_bool_flag(utcp_tool.get("strict"))
        if strict_flag and self.supports_structured_output():
            converted["strict"] = True
        cache_control_value = getattr(tool, "cache_control", None)
        if cache_control_value is None and isinstance(tool, dict):
            cache_control_value = tool.get("cache_control")
        if cache_control_value is None:
            cache_control_value = utcp_tool.get("cache_control")
        normalized_cache_control = self._normalize_cache_control(cache_control_value)
        if normalized_cache_control:
            converted["cache_control"] = normalized_cache_control
        eager_input_streaming_value = getattr(tool, "eager_input_streaming", None)
        if eager_input_streaming_value is None and isinstance(tool, dict):
            eager_input_streaming_value = tool.get("eager_input_streaming")
        eager_input_streaming_flag = self._coerce_bool_flag(eager_input_streaming_value)
        if eager_input_streaming_flag is None:
            eager_input_streaming_flag = self._coerce_bool_flag(utcp_tool.get("eager_input_streaming"))
        if eager_input_streaming_flag is not None:
            converted["eager_input_streaming"] = eager_input_streaming_flag
        defer_loading_value = getattr(tool, "defer_loading", None)
        if defer_loading_value is None and isinstance(tool, dict):
            defer_loading_value = tool.get("defer_loading")
        if defer_loading_value is None:
            defer_loading_value = utcp_tool.get("defer_loading")
        if isinstance(defer_loading_value, bool):
            converted["defer_loading"] = defer_loading_value
        if "allowed_callers" in utcp_tool:
            allowed_callers = self._normalize_allowed_callers(utcp_tool.get("allowed_callers"))
            if allowed_callers:
                converted["allowed_callers"] = allowed_callers
        return converted

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        """응답에서 도구 호출 추출"""
        tool_calls = []
        if hasattr(response, "content"):
            for content_block in response.content:
                if hasattr(content_block, "type") and content_block.type == "tool_use":
                    safe_name = content_block.name
                    original_name = self._resolve_tool_name(safe_name)
                    caller = getattr(content_block, "caller", None)
                    if hasattr(caller, "model_dump"):
                        caller = caller.model_dump(exclude_none=True)
                    elif hasattr(caller, "__dict__"):
                        caller = dict(vars(caller))
                    elif not isinstance(caller, dict):
                        caller = None
                    tool_calls.append(
                        {
                            "tool_use_id": content_block.id,
                            "name": safe_name,
                            "original_name": original_name,
                            "args": content_block.input,
                            **({"caller": caller} if isinstance(caller, dict) and caller else {}),
                        }
                    )
        return tool_calls if tool_calls else None

    def _convert_messages_for_api(self, messages: list[Message]) -> list[dict[str, Any]]:
        """
        KAIT 메시지를 Anthropic API 형식으로 변환 (AnthropicMessageFormatter 사용)

        Note: system 메시지는 제외 (별도 파라미터 처리)
        Explicit block-level cache_control은 formatter output 그대로 보존합니다.
        """
        # Formatter 사용
        non_system_messages = [m for m in messages if m.role != "system"]
        return self.formatter.format_messages(non_system_messages)
