"""Anthropic request contract helpers.

Owns provider-specific request payload assembly so transport code can stay in
the interaction mixin.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from kait_os_main.core.llm_direct.utils import normalize_thinking_effort
from kait_os_main.utils.json_utils import clone_json_value

from kait_os_main.core.llm_direct.token_policies import resolve_adaptive_output_budget

logger = logging.getLogger(__name__)


class AnthropicProviderRequestContractMixin:
    # Anthropic requires max_tokens on every request; the shared policy resolves
    # explicit config first, then model maximum minus global headroom, then 20K.

    _COUNT_TOKENS_SUPPORTED_KEYS: frozenset[str] = frozenset(
        {
            "model",
            "messages",
            "system",
            "thinking",
            "tool_choice",
            "tools",
            "output_config",
            "extra_headers",
            "extra_query",
            "timeout",
        }
    )
    _COUNT_TOKENS_EXTRA_BODY_KEYS: frozenset[str] = frozenset(
        {
            "cache_control",
            "context_management",
        }
    )
    _COUNT_TOKENS_UNSUPPORTED_KEYS: frozenset[str] = frozenset(
        {
            "max_tokens",
            "temperature",
            "container",
            "mcp_servers",
            "disable_parallel_tool_use",
            "stream",
        }
    )
    _CITABLE_SOURCE_BLOCK_TYPES: frozenset[str] = frozenset(
        {"document", "request_search_result", "search_result"}
    )
    _CITATION_BLOCK_TYPE_LABELS: dict[str, str] = {
        "document": "documents",
        "request_search_result": "search results",
        "search_result": "search results",
    }
    _FILES_API_BETA_HEADER: str = "files-api-2025-04-14"
    _COMPACTION_BETA_HEADER: str = "compact-2026-01-12"
    _CONTEXT_MANAGEMENT_BETA_HEADER: str = "context-management-2025-06-27"
    _CONTEXT_1M_BETA_HEADER: str = "context-1m-2025-08-07"
    _MCP_CLIENT_BETA_HEADER: str = "mcp-client-2025-11-20"
    _CLAUDE_CODE_OAUTH_BASE_BETAS: tuple[str, ...] = (
        "claude-code-20250219",
        "oauth-2025-04-20",
        "interleaved-thinking-2025-05-14",
        "context-management-2025-06-27",
        "prompt-caching-scope-2026-01-05",
        "structured-outputs-2025-12-15",
        "fast-mode-2026-02-01",
        "redact-thinking-2026-02-12",
        "token-efficient-tools-2026-03-28",
    )
    _CLAUDE_CODE_OAUTH_BASE_HEADERS: dict[str, str] = {
        "anthropic-version": "2023-06-01",
        "x-app": "cli",
        "x-stainless-retry-count": "0",
        "x-stainless-runtime": "node",
        "x-stainless-lang": "js",
        "x-stainless-timeout": "600",
        "user-agent": "claude-cli/2.1.63 (external, cli)",
        "x-stainless-package-version": "0.74.0",
        "x-stainless-runtime-version": "v24.3.0",
        "x-stainless-os": "MacOS",
        "x-stainless-arch": "arm64",
    }
    _COMPUTER_USE_BETA_BY_TOOL_TYPE: dict[str, str] = {
        "computer_20251124": "computer-use-2025-11-24",
        "computer_20250124": "computer-use-2025-01-24",
        "computer_20241022": "computer-use-2024-10-22",
    }
    _ADAPTIVE_THINKING_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
    )
    _ADAPTIVE_ONLY_THINKING_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-sonnet-5",
    )
    _ALWAYS_ON_THINKING_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
    )
    _OUTPUT_EFFORT_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-opus-4-5",
    )
    _MAX_OUTPUT_EFFORT_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
    )
    _XHIGH_OUTPUT_EFFORT_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-sonnet-5",
    )
    _CONTEXT_1M_MODEL_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
    )
    _CONTEXT_EDITING_MODEL_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-opus-4-5",
        "claude-opus-4-1",
        "claude-opus-4-20250514",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-sonnet-4-5",
        "claude-sonnet-4-20250514",
        "claude-haiku-4-5",
    )
    _COMPACTION_MODEL_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
    )
    _MYTHOS_PREVIEW_PREFIX: str = "claude-mythos-preview"
    _CONTEXT_EDITING_CLEAR_THINKING_TYPE: str = "clear_thinking_20251015"
    _CONTEXT_EDITING_CLEAR_TOOL_USES_TYPE: str = "clear_tool_uses_20250919"
    _SONNET_46_PREFIX: str = "claude-sonnet-4-6"
    _INTERLEAVED_THINKING_HEADER_MODELS: tuple[str, ...] = (
        "claude-sonnet-4-6",
        "claude-opus-4-5-20251101",
        "claude-opus-4-1-20250805",
        "claude-opus-4-20250514",
        "claude-sonnet-4-5-20250929",
        "claude-sonnet-4-20250514",
    )
    _CLAUDE_46_EFFORT_MAP: dict[str, str] = {
        "minimal": "low",
        "low": "low",
        "medium": "medium",
        "high": "high",
    }
    _REASONING_MODE_ALIASES: dict[str, str] = {
        "adaptive": "adaptive",
        "auto": "auto",
        "enabled": "enabled",
        "extended": "enabled",
        "legacy": "enabled",
        "manual": "enabled",
    }
    _SAMPLING_OMIT_FIELDS: frozenset[str] = frozenset({"temperature", "top_p", "top_k"})
    _SAMPLING_OMIT_FALLBACK_PREFIXES: tuple[str, ...] = (
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-sonnet-5",
    )

    def _normalize_tool_allowed_callers(self, tool: Any) -> set[str]:
        raw_allowed_callers = self._get_attr_or_item(tool, "allowed_callers", None)
        if not hasattr(self, "_normalize_allowed_callers"):
            return set()
        return set(self._normalize_allowed_callers(raw_allowed_callers))

    def _is_programmatic_tool(self, tool: Any) -> bool:
        return self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST in self._normalize_tool_allowed_callers(tool)

    def _is_programmatic_only_tool(self, tool: Any) -> bool:
        allowed_callers = self._normalize_tool_allowed_callers(tool)
        return (
            self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST in allowed_callers
            and "direct" not in allowed_callers
        )

    def _supports_programmatic_tool_calling_contract(self) -> bool:
        return self._resolve_code_execution_tool_type() == self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST

    def _uses_adaptive_thinking_contract(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        if self._is_opus_47_or_later_model():
            return True
        return any(model_name.startswith(prefix) for prefix in self._ADAPTIVE_THINKING_PREFIXES)

    def _is_sonnet_46_model(self) -> bool:
        return self._normalize_model_identifier(self.model).startswith(self._SONNET_46_PREFIX)

    def _is_opus_46_model(self) -> bool:
        return self._normalize_model_identifier(self.model).startswith("claude-opus-4-6")

    def _is_adaptive_only_thinking_model(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return any(model_name.startswith(prefix) for prefix in self._ADAPTIVE_ONLY_THINKING_PREFIXES)

    def _is_always_on_thinking_model(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return any(model_name.startswith(prefix) for prefix in self._ALWAYS_ON_THINKING_PREFIXES)

    def _is_mythos_preview_model(self) -> bool:
        return self._normalize_model_identifier(self.model).startswith(self._MYTHOS_PREVIEW_PREFIX)

    def _is_opus_47_or_later_model(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        match = re.match(r"^claude-opus-4-(\d+)(?:\b|-|$)", model_name)
        if not match:
            return False
        return int(match.group(1)) >= 7

    def _supports_output_effort_contract(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        if self._is_opus_47_or_later_model():
            return True
        return any(model_name.startswith(prefix) for prefix in self._OUTPUT_EFFORT_PREFIXES)

    def _supports_max_output_effort(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return self._is_opus_47_or_later_model() or any(
            model_name.startswith(prefix) for prefix in self._MAX_OUTPUT_EFFORT_PREFIXES
        )

    def _supports_xhigh_output_effort(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return self._is_opus_47_or_later_model() or any(
            model_name.startswith(prefix) for prefix in self._XHIGH_OUTPUT_EFFORT_PREFIXES
        )

    def _supports_interleaved_thinking_header(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return model_name in self._INTERLEAVED_THINKING_HEADER_MODELS

    def _supports_context_1m_contract(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return any(model_name.startswith(prefix) for prefix in self._CONTEXT_1M_MODEL_PREFIXES)

    def _supports_context_editing_contract(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return any(model_name.startswith(prefix) for prefix in self._CONTEXT_EDITING_MODEL_PREFIXES)

    def _supports_compaction_contract(self) -> bool:
        model_name = self._normalize_model_identifier(self.model)
        return any(model_name.startswith(prefix) for prefix in self._COMPACTION_MODEL_PREFIXES)

    @staticmethod
    def _iter_manifest_model_entries(manifest: dict[str, Any]):
        supported_models = manifest.get("supported_models")
        if isinstance(supported_models, list):
            for model_info in supported_models:
                if isinstance(model_info, dict):
                    yield model_info

        supported_models_by_auth_mode = manifest.get("supported_models_by_auth_mode")
        if not isinstance(supported_models_by_auth_mode, dict):
            return

        for auth_models in supported_models_by_auth_mode.values():
            if not isinstance(auth_models, list):
                continue
            for model_info in auth_models:
                if isinstance(model_info, dict):
                    yield model_info

    def _manifest_model_matches(self, model_info: dict[str, Any], model_name: str) -> bool:
        candidates: list[Any] = [model_info.get("id"), model_info.get("api_alias")]

        aliases = model_info.get("aliases")
        if isinstance(aliases, list):
            candidates.extend(aliases)

        cloud_ids = model_info.get("cloud_ids")
        if isinstance(cloud_ids, dict):
            candidates.extend(cloud_ids.values())

        for candidate in candidates:
            candidate_name = self._normalize_model_identifier(candidate)
            if not candidate_name:
                continue
            if model_name == candidate_name or model_name.startswith(f"{candidate_name}-"):
                return True
        return False

    def _resolve_manifest_max_output_tokens(self) -> int | None:
        """Return the manifest max_output_tokens for the current model, if known."""
        try:
            manifest = getattr(self, "manifest", None)
        except Exception as exc:  # pragma: no cover - defensive for plugin manifests
            logger.debug("[Anthropic] Failed to inspect manifest max_output_tokens: %s", exc)
            return None
        if not isinstance(manifest, dict):
            return None

        model_name = self._normalize_model_identifier(self.model)
        for model_info in self._iter_manifest_model_entries(manifest):
            if not self._manifest_model_matches(model_info, model_name):
                continue
            for key in ("max_output_tokens", "max_tokens"):
                parsed = self._parse_positive_int(model_info.get(key))
                if parsed:
                    return parsed
        return None

    def _resolve_max_tokens(self) -> int:
        """Return explicit-first, model-aware output budget for Anthropic requests."""
        return resolve_adaptive_output_budget(
            explicit_values=(
                self.config.get("max_tokens"),
                self.config.get("output_token_limit"),
                self.config.get("max_output_tokens"),
            ),
            model_max_output=self._resolve_manifest_max_output_tokens(),
        )

    def _resolve_model_sampling_constraints(self) -> dict[str, Any]:
        model_name = self._normalize_model_identifier(self.model)
        manifest = None
        try:
            manifest = getattr(self, "manifest", None)
        except Exception as exc:  # pragma: no cover - defensive for plugin manifests
            logger.debug("[Anthropic] Failed to inspect manifest sampling constraints: %s", exc)

        if isinstance(manifest, dict):
            for model_info in self._iter_manifest_model_entries(manifest):
                if not self._manifest_model_matches(model_info, model_name):
                    continue
                constraints = model_info.get("sampling_constraints")
                if isinstance(constraints, dict):
                    return constraints

        if any(model_name.startswith(prefix) for prefix in self._SAMPLING_OMIT_FALLBACK_PREFIXES):
            return {field: "omit" for field in self._SAMPLING_OMIT_FIELDS}

        return {}

    def _apply_model_sampling_constraints(self, kwargs: dict[str, Any]) -> None:
        constraints = self._resolve_model_sampling_constraints()
        if not constraints:
            return

        omitted_fields: list[str] = []
        for field in sorted(self._SAMPLING_OMIT_FIELDS):
            action = str(constraints.get(field) or "").strip().lower()
            if action != "omit" or field not in kwargs:
                continue
            kwargs.pop(field, None)
            omitted_fields.append(field)

        if not omitted_fields:
            return

        explicitly_configured = [field for field in omitted_fields if field in self.config]
        if explicitly_configured:
            logger.warning(
                "[Anthropic] Omitting unsupported sampling parameter(s) for model '%s': %s",
                self.model,
                ", ".join(explicitly_configured),
            )
        else:
            logger.debug(
                "[Anthropic] Omitting manifest-constrained default sampling parameter(s) for model '%s': %s",
                self.model,
                ", ".join(omitted_fields),
            )

    def _uses_claude_code_oauth_contract(self) -> bool:
        token = str(getattr(self, "bearer_token", "") or "").strip().lower()
        return "sk-ant-oat" in token

    @staticmethod
    def _append_beta_flag(beta_flags: list[str], beta_flag: str) -> None:
        normalized = str(beta_flag or "").strip()
        if normalized and normalized not in beta_flags:
            beta_flags.append(normalized)

    @staticmethod
    def _normalize_raw_effort_token(effort: Any) -> str:
        return str(effort or "").strip().lower()

    def _normalize_anthropic_effort_for_budget(self, effort: Any) -> Any:
        normalized = self._normalize_raw_effort_token(effort)
        if normalized != "max":
            return effort
        if not self._supports_max_output_effort():
            raise ValueError(
                "Anthropic output_config.effort='max' is only supported on Claude Opus 4.7, "
                "Claude Opus 4.6, and Claude Sonnet 4.6."
            )
        return "xhigh"

    def _map_output_effort(self, effort: Any) -> str | None:
        raw_effort = self._normalize_raw_effort_token(effort)
        if raw_effort == "max":
            if not self._supports_max_output_effort():
                raise ValueError(
                    "Anthropic output_config.effort='max' is only supported on Claude Opus 4.7, "
                    "Claude Opus 4.6, and Claude Sonnet 4.6."
                )
            return "max"
        normalized = normalize_thinking_effort(effort, default="auto")
        if normalized in {"auto", "none"}:
            return None
        if normalized == "xhigh":
            if self._supports_xhigh_output_effort():
                return "xhigh"
            return "max" if self._supports_max_output_effort() else "high"
        mapped = self._CLAUDE_46_EFFORT_MAP.get(normalized)
        if mapped:
            return mapped
        logger.warning("[Anthropic] Unknown effort '%s'; fallback to medium", effort)
        return "medium"

    def get_prompt_tools_payload(self, messages: list[Any], *, streaming: bool = True) -> Any:
        import copy

        projection = copy.copy(self)
        projection._tool_name_map = dict(self._tool_name_map)
        projection._reverse_tool_name_map = dict(self._reverse_tool_name_map)
        return projection._resolve_request_tools()

    def _resolve_request_tools(self) -> list[dict[str, Any]] | None:
        final_tools: list[dict[str, Any]] = []

        native_tools = self._build_native_tools_from_config()
        if native_tools:
            final_tools.extend(native_tools)

        for tool_config in self.config.get("tools", []) or []:
            if isinstance(tool_config, dict) and "type" in tool_config:
                final_tools.append(tool_config)
                continue

            converted_tool = self._convert_utcp_to_native(tool_config)
            if converted_tool and converted_tool.get("name"):
                final_tools.append(converted_tool)

        return final_tools or None

    def _resolve_reasoning_mode(self, reasoning_config: dict[str, Any]) -> str:
        raw_mode = (
            reasoning_config.get("mode")
            or reasoning_config.get("thinking_mode")
            or self.config.get("reasoning_mode")
            or "auto"
        )
        normalized = str(raw_mode).strip().lower()
        return self._REASONING_MODE_ALIASES.get(normalized, "auto")

    @staticmethod
    def _ensure_output_config(kwargs: dict[str, Any]) -> dict[str, Any]:
        output_config = kwargs.get("output_config")
        if not isinstance(output_config, dict):
            output_config = {}
            kwargs["output_config"] = output_config
        return output_config

    def _apply_output_effort(self, kwargs: dict[str, Any], effort: Any) -> None:
        mapped_effort = self._map_output_effort(effort)
        if not mapped_effort:
            return
        self._ensure_output_config(kwargs)["effort"] = mapped_effort

    def _apply_reasoning_request(self, kwargs: dict[str, Any]) -> None:
        reasoning_config = self.config.get("reasoning", {}) or {}
        if not reasoning_config:
            return

        enabled_flag = reasoning_config.get("enabled")
        show_reasoning_flag = reasoning_config.get("show_reasoning")
        force_disable = enabled_flag is False or show_reasoning_flag is False
        effort = reasoning_config.get("effort")
        reasoning_mode = self._resolve_reasoning_mode(reasoning_config)

        if self._supports_output_effort_contract():
            self._apply_output_effort(kwargs, effort)

        if self._is_always_on_thinking_model() and (
            force_disable or normalize_thinking_effort(effort, default="auto") == "none"
        ):
            raise ValueError(
                "Claude Fable/Mythos 5 always-on thinking cannot be disabled; omit reasoning.enabled=false/effort=none."
            )

        if force_disable or normalize_thinking_effort(effort, default="auto") == "none":
            kwargs["thinking"] = {"type": "disabled"}
            return

        if self._is_adaptive_only_thinking_model() and reasoning_mode == "enabled":
            raise ValueError(
                "Claude Fable/Mythos 5, Claude Opus 4.8/4.7, and Claude Sonnet 5 do not accept "
                "thinking.type='enabled' with budget_tokens; use thinking.type='adaptive' with output_config.effort."
            )

        if self._uses_adaptive_thinking_contract() and reasoning_mode != "enabled":
            kwargs["thinking"] = {"type": "adaptive"}
            return

        thinking_payload = {"type": "enabled"}
        if effort:
            budget = self._resolve_reasoning_budget_tokens(self._normalize_anthropic_effort_for_budget(effort))
            if budget <= 0:
                kwargs["thinking"] = {"type": "disabled"}
                return
            thinking_payload["budget_tokens"] = budget

        if len(thinking_payload) > 1 or enabled_flag is True or show_reasoning_flag is True:
            kwargs["thinking"] = thinking_payload

    def _allows_interleaved_budget_over_max_tokens(self, kwargs: dict[str, Any]) -> bool:
        thinking_payload = kwargs.get("thinking")
        if not isinstance(thinking_payload, dict) or thinking_payload.get("type") != "enabled":
            return False
        if not self._supports_interleaved_thinking_header():
            return False
        tools = kwargs.get("tools")
        return isinstance(tools, list) and bool(tools)

    def _finalize_thinking_request_contract(self, kwargs: dict[str, Any]) -> None:
        thinking_payload = kwargs.get("thinking")
        if not isinstance(thinking_payload, dict):
            return
        if thinking_payload.get("type") != "enabled":
            return
        if not self._allows_interleaved_budget_over_max_tokens(kwargs):
            self._ensure_thinking_max_tokens(kwargs, thinking_payload)
        self._enforce_thinking_temperature(kwargs)

    def _apply_structured_output_request(self, kwargs: dict[str, Any]) -> None:
        if not self.response_schema or not self.supports_structured_output():
            return
        self._ensure_output_config(kwargs)["format"] = {
            "type": "json_schema",
            "schema": self.response_schema,
        }

    @classmethod
    def _iter_nested_content_blocks(cls, content: Any):
        if isinstance(content, list):
            for item in content:
                yield from cls._iter_nested_content_blocks(item)
            return
        if not isinstance(content, dict):
            return

        yield content

        nested_content = content.get("content")
        if isinstance(nested_content, list):
            for item in nested_content:
                yield from cls._iter_nested_content_blocks(item)

    @staticmethod
    def _read_message_role(message: Any) -> str:
        if isinstance(message, dict):
            role = message.get("role")
        else:
            role = getattr(message, "role", None)
        return str(role or "").strip().lower()

    @staticmethod
    def _read_message_content(message: Any) -> Any:
        if isinstance(message, dict):
            return message.get("content")
        return getattr(message, "content", None)

    def _request_uses_file_api(self, chat_messages: list[dict[str, Any]]) -> bool:
        for message in chat_messages:
            if not isinstance(message, dict):
                continue
            for block in self._iter_nested_content_blocks(message.get("content")):
                block_type = str(block.get("type") or "").strip().lower()
                if block_type == "container_upload":
                    file_id = block.get("file_id")
                    if isinstance(file_id, str) and file_id.strip():
                        return True
                source = block.get("source")
                if not isinstance(source, dict):
                    continue
                if str(source.get("type") or "").strip().lower() == "file":
                    return True
        return False

    def _resolve_request_container(self) -> str | None:
        processor_config = self.config.get("config", self.config)
        if not isinstance(processor_config, dict):
            return None

        raw_container = processor_config.get("container")
        if not isinstance(raw_container, str):
            return None

        container_id = raw_container.strip()
        return container_id or None

    def _resolve_context_management(self) -> dict[str, Any] | None:
        processor_config = self.config.get("config", self.config)
        if not isinstance(processor_config, dict):
            return None

        raw_context_management = processor_config.get("context_management")
        if not isinstance(raw_context_management, dict) or not raw_context_management:
            return None

        return clone_json_value(raw_context_management)

    @staticmethod
    def _iter_context_management_edits(context_management: dict[str, Any] | None) -> list[dict[str, Any]]:
        if not isinstance(context_management, dict):
            return []
        raw_edits = context_management.get("edits")
        if not isinstance(raw_edits, list):
            return []
        return [edit for edit in raw_edits if isinstance(edit, dict) and edit]

    def _extract_compaction_edit(self, context_management: dict[str, Any] | None) -> dict[str, Any] | None:
        for edit in self._iter_context_management_edits(context_management):
            if str(edit.get("type") or "").strip() == "compact_20260112":
                return edit
        return None

    def _extract_context_editing_edits(self, context_management: dict[str, Any] | None) -> list[dict[str, Any]]:
        supported_edit_types = {
            self._CONTEXT_EDITING_CLEAR_THINKING_TYPE,
            self._CONTEXT_EDITING_CLEAR_TOOL_USES_TYPE,
        }
        return [
            edit
            for edit in self._iter_context_management_edits(context_management)
            if str(edit.get("type") or "").strip() in supported_edit_types
        ]

    def _uses_context_management_beta_contract(self, context_management: dict[str, Any] | None) -> bool:
        if not isinstance(context_management, dict) or not context_management:
            return False

        edits = self._iter_context_management_edits(context_management)
        if not edits:
            return True

        return any(str(edit.get("type") or "").strip() != "compact_20260112" for edit in edits)

    def _resolve_request_mcp_servers(self) -> list[dict[str, Any]] | None:
        processor_config = self.config.get("config", self.config)
        if not isinstance(processor_config, dict):
            return None

        raw_mcp_servers = processor_config.get("mcp_servers")
        if raw_mcp_servers is None:
            raw_mcp_servers = processor_config.get("mcpServers")
        if not isinstance(raw_mcp_servers, list) or not raw_mcp_servers:
            return None

        normalized_servers = [clone_json_value(server) for server in raw_mcp_servers if isinstance(server, dict) and server]
        return normalized_servers or None

    def _resolve_context_1m_requested(self) -> bool:
        processor_config = self.config.get("config", self.config)
        llm_provider = processor_config.get("llm_provider") if isinstance(processor_config, dict) else {}
        token_settings = processor_config.get("token_settings") if isinstance(processor_config, dict) else {}
        token_budget = processor_config.get("token_budget") if isinstance(processor_config, dict) else {}

        bool_candidates = (
            self.config.get("context_1m"),
            processor_config.get("context_1m") if isinstance(processor_config, dict) else None,
            processor_config.get("enable_context_1m") if isinstance(processor_config, dict) else None,
            processor_config.get("context_window_1m") if isinstance(processor_config, dict) else None,
            llm_provider.get("context_1m") if isinstance(llm_provider, dict) else None,
        )
        for candidate in bool_candidates:
            if self._coerce_bool_flag(candidate) is True:
                return True

        if isinstance(token_settings, dict):
            context_1m_config = token_settings.get("context_1m")
            if isinstance(context_1m_config, dict):
                if self._coerce_bool_flag(context_1m_config.get("enabled")) is True:
                    return True
            elif self._coerce_bool_flag(context_1m_config) is True:
                return True

        # Do not infer the Anthropic context-1m beta from passive numeric metadata
        # such as context_window/max_input_tokens/token budgets. Those values are
        # often persisted by model/profile selection even when the explicit UI
        # checkbox is off; treating them as opt-in causes unsupported custom or
        # legacy models to fail before request dispatch. The beta/header contract
        # is request-affecting, so only explicit context_1m booleans opt in.
        return False

    @staticmethod
    def _parse_positive_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if value > 0 else None
        if isinstance(value, float):
            parsed = int(value)
            return parsed if parsed > 0 else None
        if isinstance(value, str):
            stripped = value.strip().replace(",", "").replace("_", "")
            if not stripped:
                return None
            try:
                parsed = int(float(stripped))
            except ValueError:
                return None
            return parsed if parsed > 0 else None
        return None

    def _collect_citation_enabled_flags(self, chat_messages: list[dict[str, Any]]) -> dict[str, set[bool]]:
        flags_by_type: dict[str, set[bool]] = {}
        for message in chat_messages:
            if not isinstance(message, dict):
                continue
            for block in self._iter_nested_content_blocks(message.get("content")):
                block_type = str(block.get("type") or "").strip().lower()
                if block_type not in self._CITABLE_SOURCE_BLOCK_TYPES:
                    continue
                citations = block.get("citations")
                enabled = isinstance(citations, dict) and citations.get("enabled") is True
                flags_by_type.setdefault(block_type, set()).add(enabled)
        return flags_by_type

    def _collect_source_message_citation_enabled_flags(self, messages: list[Any]) -> dict[str, set[bool]]:
        flags_by_type: dict[str, set[bool]] = {}
        for message in messages:
            if self._read_message_role(message) == "system":
                continue
            for block in self._iter_nested_content_blocks(self._read_message_content(message)):
                block_type = str(block.get("type") or "").strip().lower()
                if block_type not in self._CITABLE_SOURCE_BLOCK_TYPES:
                    continue
                citations = block.get("citations")
                enabled = isinstance(citations, dict) and citations.get("enabled") is True
                flags_by_type.setdefault(block_type, set()).add(enabled)
        return flags_by_type

    @staticmethod
    def _merge_citation_enabled_flags(
        base_flags: dict[str, set[bool]],
        extra_flags: dict[str, set[bool]],
    ) -> dict[str, set[bool]]:
        merged = {block_type: set(flags) for block_type, flags in base_flags.items()}
        for block_type, flags in extra_flags.items():
            merged.setdefault(block_type, set()).update(flags)
        return merged

    def _validate_citation_block_consistency(self, citation_flags_by_type: dict[str, set[bool]]) -> None:
        for block_type, flags in citation_flags_by_type.items():
            if flags != {False, True}:
                continue
            block_label = self._CITATION_BLOCK_TYPE_LABELS.get(block_type, block_type)
            raise ValueError(
                f"Anthropic {block_label} citations must be enabled for all blocks in a request or disabled for all of them."
            )

    def _request_uses_citations(self, citation_flags_by_type: dict[str, set[bool]]) -> bool:
        return any(True in flags for flags in citation_flags_by_type.values())

    def _collect_tool_beta_headers(self, tools: Any) -> list[str]:
        if not isinstance(tools, list):
            return []

        computer_beta_headers: set[str] = set()
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            tool_type = str(tool.get("type") or "").strip()
            if not tool_type:
                continue
            beta_header = self._COMPUTER_USE_BETA_BY_TOOL_TYPE.get(tool_type)
            if beta_header:
                computer_beta_headers.add(beta_header)

        if len(computer_beta_headers) > 1:
            raise ValueError("Anthropic computer tool versions cannot be mixed within one request.")

        return list(computer_beta_headers)

    def _build_extra_headers(
        self,
        kwargs: dict[str, Any],
        *,
        request_uses_file_api: bool = False,
        uses_compaction: bool = False,
        uses_context_1m: bool = False,
        uses_context_management: bool = False,
        uses_mcp_client: bool = False,
    ) -> dict[str, str] | None:
        beta_flags: list[str] = []
        extra_headers: dict[str, str] = {}
        uses_claude_oauth = self._uses_claude_code_oauth_contract()

        if uses_claude_oauth:
            extra_headers.update(self._CLAUDE_CODE_OAUTH_BASE_HEADERS)
            for beta_flag in self._CLAUDE_CODE_OAUTH_BASE_BETAS:
                self._append_beta_flag(beta_flags, beta_flag)

        thinking_payload = kwargs.get("thinking")
        if (
            self._supports_interleaved_thinking_header()
            and isinstance(thinking_payload, dict)
            and thinking_payload.get("type") == "enabled"
        ):
            self._append_beta_flag(beta_flags, "interleaved-thinking-2025-05-14")

        if request_uses_file_api:
            self._append_beta_flag(beta_flags, self._FILES_API_BETA_HEADER)

        if uses_context_1m:
            if uses_claude_oauth:
                logger.warning(
                    "[Anthropic] Ignoring context_1m beta for Claude OAuth token on model '%s'; upstream rejects context-1m with OAuth auth.",
                    self.model,
                )
            else:
                self._append_beta_flag(beta_flags, self._CONTEXT_1M_BETA_HEADER)

        if uses_compaction:
            self._append_beta_flag(beta_flags, self._COMPACTION_BETA_HEADER)

        if uses_context_management:
            self._append_beta_flag(beta_flags, self._CONTEXT_MANAGEMENT_BETA_HEADER)

        if uses_mcp_client:
            self._append_beta_flag(beta_flags, self._MCP_CLIENT_BETA_HEADER)

        for beta_header in self._collect_tool_beta_headers(kwargs.get("tools")):
            self._append_beta_flag(beta_flags, beta_header)

        if beta_flags:
            extra_headers["anthropic-beta"] = ",".join(beta_flags)

        if not extra_headers:
            return None
        return extra_headers

    def _normalize_tool_choice_for_thinking(self, kwargs: dict[str, Any]) -> None:
        thinking_payload = kwargs.get("thinking")
        if not isinstance(thinking_payload, dict):
            return
        if thinking_payload.get("type") not in {"enabled", "adaptive"}:
            return

        tool_choice = kwargs.get("tool_choice")
        if not isinstance(tool_choice, dict):
            return

        tool_choice_type = str(tool_choice.get("type") or "").strip().lower()
        if tool_choice_type in {"any", "tool"}:
            logger.warning(
                "[Anthropic] thinking does not support forced tool_choice '%s'; downgrading to auto",
                tool_choice_type,
            )
            self._downgrade_tool_choice_to_auto(kwargs)

    @staticmethod
    def _downgrade_tool_choice_to_auto(kwargs: dict[str, Any]) -> None:
        replacement: dict[str, Any] = {"type": "auto"}
        tool_choice = kwargs.get("tool_choice")
        if isinstance(tool_choice, dict) and "disable_parallel_tool_use" in tool_choice:
            replacement["disable_parallel_tool_use"] = tool_choice["disable_parallel_tool_use"]
        kwargs["tool_choice"] = replacement

    def _normalize_tool_choice_for_model_contract(self, kwargs: dict[str, Any]) -> None:
        tool_choice = kwargs.get("tool_choice")
        if not isinstance(tool_choice, dict):
            return
        if not self._is_mythos_preview_model():
            return

        tool_choice_type = str(tool_choice.get("type") or "").strip().lower()
        if tool_choice_type in {"any", "tool"}:
            logger.warning(
                "[Anthropic] Claude Mythos Preview does not support forced tool_choice '%s'; downgrading to auto",
                tool_choice_type,
            )
            self._downgrade_tool_choice_to_auto(kwargs)

    def _validate_programmatic_tool_calling_contract(self, kwargs: dict[str, Any]) -> None:
        tools = kwargs.get("tools")
        if not isinstance(tools, list):
            return

        programmatic_tools = [tool for tool in tools if isinstance(tool, dict) and self._is_programmatic_tool(tool)]
        if not programmatic_tools:
            return

        if not self._supports_programmatic_tool_calling_contract():
            raise ValueError(
                "Anthropic programmatic tool calling requires code_execution_20260120-compatible models."
            )

        has_programmatic_code_execution = any(
            isinstance(tool, dict)
            and str(tool.get("name") or "").strip() == "code_execution"
            and str(tool.get("type") or "").strip() == self.ANTHROPIC_CODE_EXECUTION_TOOL_TYPE_LATEST
            for tool in tools
        )
        if not has_programmatic_code_execution:
            raise ValueError("Anthropic programmatic tool calling requires code_execution_20260120.")

        tool_choice = kwargs.get("tool_choice")
        if isinstance(tool_choice, dict) and tool_choice.get("disable_parallel_tool_use") is True:
            raise ValueError(
                "Anthropic programmatic tool calling is incompatible with disable_parallel_tool_use."
            )

        for tool in programmatic_tools:
            if self._coerce_bool_flag(self._get_attr_or_item(tool, "strict", None)) is True:
                raise ValueError("Anthropic programmatic tool calling does not support strict tools.")

        tool_choice = kwargs.get("tool_choice")
        if not isinstance(tool_choice, dict):
            return
        if str(tool_choice.get("type") or "").strip().lower() != "tool":
            return

        forced_name = str(tool_choice.get("name") or "").strip()
        if not forced_name:
            return

        forced_tool = next(
            (
                tool
                for tool in tools
                if isinstance(tool, dict) and str(tool.get("name") or "").strip() == forced_name
            ),
            None,
        )
        if forced_tool and self._is_programmatic_only_tool(forced_tool):
            raise ValueError("Anthropic tool_choice cannot force programmatic-only tools.")

    def _validate_context_1m_contract(self, *, uses_context_1m: bool) -> None:
        if not uses_context_1m:
            return
        if self._supports_context_1m_contract():
            return
        raise ValueError(
            "Anthropic 1M context window requires Claude Fable 5, Claude Mythos 5, Claude Opus 4.8, Claude Opus 4.7, Claude Opus 4.6, Claude Sonnet 5, or Claude Sonnet 4.6."
        )

    def _validate_context_editing_contract(self, context_management: dict[str, Any] | None) -> None:
        context_editing_edits = self._extract_context_editing_edits(context_management)
        if not context_editing_edits:
            return

        if not self._supports_context_editing_contract():
            raise ValueError(
                "Anthropic context editing requires Claude Opus 4.6/4.5/4.1/4, Claude Sonnet 4.6/4.5/4, or Claude Haiku 4.5."
            )

        clear_thinking_index: int | None = None
        clear_tool_uses_index: int | None = None
        for index, edit in enumerate(self._iter_context_management_edits(context_management)):
            edit_type = str(edit.get("type") or "").strip()
            if edit_type == self._CONTEXT_EDITING_CLEAR_THINKING_TYPE and clear_thinking_index is None:
                clear_thinking_index = index
            elif edit_type == self._CONTEXT_EDITING_CLEAR_TOOL_USES_TYPE and clear_tool_uses_index is None:
                clear_tool_uses_index = index

        if (
            clear_thinking_index is not None
            and clear_tool_uses_index is not None
            and clear_thinking_index > clear_tool_uses_index
        ):
            raise ValueError(
                "Anthropic context editing requires clear_thinking_20251015 to appear before clear_tool_uses_20250919."
            )

    def _validate_compaction_contract(self, context_management: dict[str, Any] | None) -> bool:
        compact_edit = self._extract_compaction_edit(context_management)
        if not isinstance(compact_edit, dict):
            return False

        if not self._supports_compaction_contract():
            raise ValueError("Anthropic server-side compaction requires Claude Opus 4.6 or Claude Sonnet 4.6.")

        trigger = compact_edit.get("trigger")
        if not isinstance(trigger, dict):
            return True

        trigger_type = str(trigger.get("type") or "input_tokens").strip().lower()
        if trigger_type != "input_tokens":
            raise ValueError("Anthropic compaction trigger.type must be 'input_tokens'.")

        trigger_value = self._parse_positive_int(trigger.get("value"))
        if trigger_value is not None and trigger_value < 50000:
            raise ValueError("Anthropic compaction trigger.value must be at least 50000.")

        return True

    def _prepare_request_kwargs(self, messages: list[Any]) -> dict[str, Any]:
        system_msgs: list[str] = []
        for msg in messages:
            if getattr(msg, "role", None) != "system":
                continue
            system_text = self._extract_system_text_content(getattr(msg, "content", None))
            if system_text:
                system_msgs.append(system_text)

        chat_messages = self._convert_messages_for_api(messages)
        citation_flags_by_type = self._merge_citation_enabled_flags(
            self._collect_citation_enabled_flags(chat_messages),
            self._collect_source_message_citation_enabled_flags(messages),
        )
        self._validate_citation_block_consistency(citation_flags_by_type)
        request_uses_citations = self._request_uses_citations(citation_flags_by_type)
        request_uses_file_api = self._request_uses_file_api(chat_messages)
        uses_context_1m = self._resolve_context_1m_requested()
        self._reset_tool_name_maps()
        tools = self._resolve_request_tools()

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": chat_messages,
            "max_tokens": self._resolve_max_tokens(),
        }

        cache_control = self._resolve_request_cache_control() if hasattr(self, "_resolve_request_cache_control") else None
        if cache_control:
            kwargs["cache_control"] = cache_control

        request_container = self._resolve_request_container()
        if request_container:
            kwargs["container"] = request_container

        context_management = self._resolve_context_management()
        if context_management:
            kwargs["context_management"] = context_management
        self._validate_context_editing_contract(context_management)
        uses_compaction = self._validate_compaction_contract(context_management)
        uses_context_management = self._uses_context_management_beta_contract(context_management)

        mcp_servers = self._resolve_request_mcp_servers()
        if mcp_servers:
            kwargs["mcp_servers"] = mcp_servers

        self._apply_reasoning_request(kwargs)

        if system_msgs:
            kwargs["system"] = self._apply_system_caching(system_msgs)

        if tools:
            kwargs["tools"] = tools

        configured_tool_choice = self._build_tool_choice(self.config.get("tool_choice"), tools)
        if configured_tool_choice:
            kwargs["tool_choice"] = configured_tool_choice

        disable_parallel = self.config.get("disable_parallel_tool_use")
        coerced_disable_parallel = self._coerce_bool_flag(disable_parallel)
        if coerced_disable_parallel is True:
            if not tools:
                logger.debug(
                    "[Anthropic] Ignoring disable_parallel_tool_use=true because request has no tools."
                )
            else:
                tool_choice = kwargs.get("tool_choice")
                if not isinstance(tool_choice, dict):
                    tool_choice = {"type": "auto"}
                    kwargs["tool_choice"] = tool_choice
                tool_choice["disable_parallel_tool_use"] = True

        self._normalize_tool_choice_for_thinking(kwargs)
        self._normalize_tool_choice_for_model_contract(kwargs)
        self._finalize_thinking_request_contract(kwargs)
        self._validate_programmatic_tool_calling_contract(kwargs)
        self._validate_context_1m_contract(uses_context_1m=uses_context_1m)

        if request_uses_citations and self.response_schema and self.supports_structured_output():
            raise ValueError("Anthropic citations are incompatible with structured outputs (output_config.format).")

        self._apply_structured_output_request(kwargs)
        self._apply_model_sampling_constraints(kwargs)
        extra_headers = self._build_extra_headers(
            kwargs,
            request_uses_file_api=request_uses_file_api,
            uses_compaction=uses_compaction,
            uses_context_1m=uses_context_1m,
            uses_context_management=uses_context_management,
            uses_mcp_client=bool(mcp_servers)
            or any(
                isinstance(tool, dict) and str(tool.get("type") or "").strip() == "mcp_toolset"
                for tool in (tools or [])
            ),
        )
        if extra_headers:
            kwargs["extra_headers"] = extra_headers

        self._last_request_pricing_conditions = self._observe_request_pricing_conditions(kwargs)

        return kwargs

    def _observe_request_pricing_conditions(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Record the priced properties of the request about to be sent.

        Derived from the finished payload rather than from configuration, so the
        record describes what actually went out. A property this method cannot decide
        is OMITTED, never defaulted: a reader treats an absent observation as unknown
        and keeps the surcharge unproven, which is the whole point of recording it.
        """

        observations: dict[str, Any] = {}

        # Anthropic prices a 1h cache write above the default 5m ephemeral write.
        # No cache_control at all means nothing was written to cache, which is
        # likewise free of the 1h surcharge.
        cache_control = kwargs.get("cache_control")
        if cache_control is None:
            observations["cache_ttl"] = "5m"
        elif isinstance(cache_control, dict):
            ttl = cache_control.get("ttl")
            observations["cache_ttl"] = ttl.strip().lower() if isinstance(ttl, str) and ttl.strip() else "5m"

        # This builder serves the synchronous Messages API only. A batch submission
        # would be a different client call, which would have to record its own value.
        observations["batch"] = False

        # Fast mode is gated by a beta header; claiming its absence is only honest
        # when that header is not on the request at all.
        extra_headers = kwargs.get("extra_headers")
        beta_header = str(extra_headers.get("anthropic-beta") or "") if isinstance(extra_headers, dict) else ""
        if "fast-mode" not in beta_header and "service_tier" not in kwargs:
            observations["fast_mode"] = False

        # Anthropic's first-party endpoint is the globally priced one. A configured
        # base_url may be a regional deployment or a gateway, so the geography stops
        # being decidable from here and the observation is withheld.
        if self._extract_base_url() is None:
            observations["inference_geo"] = "global"

        return observations

    def _prepare_input_token_count_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        count_kwargs = clone_json_value(kwargs)

        for key in self._COUNT_TOKENS_UNSUPPORTED_KEYS:
            count_kwargs.pop(key, None)

        extra_body: dict[str, Any] = {}
        raw_extra_body = count_kwargs.pop("extra_body", None)
        if isinstance(raw_extra_body, dict):
            extra_body.update(clone_json_value(raw_extra_body))

        for key in self._COUNT_TOKENS_EXTRA_BODY_KEYS:
            value = count_kwargs.pop(key, None)
            if value is not None:
                extra_body[key] = value

        model_name = count_kwargs.get("model")
        if not isinstance(model_name, str) or not model_name.strip():
            count_kwargs["model"] = self.model

        filtered_kwargs: dict[str, Any] = {}
        for key, value in count_kwargs.items():
            if key not in self._COUNT_TOKENS_SUPPORTED_KEYS or value is None:
                continue
            filtered_kwargs[key] = value

        if extra_body:
            filtered_kwargs["extra_body"] = extra_body

        return filtered_kwargs
