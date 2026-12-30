"""OpenAI provider Responses API helpers (logic-preserving extraction)."""

import json
import logging
import math
import warnings
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.common.markdown_media import build_image_markdown
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    normalize_request_conditions,
)
from kait_os_main.core.common.token_usage import USAGE_REPORTING_KEY, build_usage_reporting_payload
from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible

from ..compatibility import OpenAICompatibility
from ..persistent_reasoning import (
    PERSISTENT_DIRECT_INPUT_TYPES,
    PERSISTENT_REASONING_DEADLINE,
    TIMING_ITEM_TYPES,
    append_configuration_update_after_tool_output,
    build_timing_content_part,
    deadline_requires_renewal,
    ensure_clock_tool,
    request_uses_persistent_reasoning,
    resolve_persistent_reasoning_settings,
    resolve_previous_deadline_from_messages,
    summarize_timing_items,
    validate_persistent_reasoning_request,
)
from .invocation import resolve_openai_compatible_provider_name
from .invocation_parts.runtime.media_inputs import enforce_media_wire_contract
from .responses_request_policy import strip_model_unsupported_include_tokens
from .tools import normalize_openai_tool_definition

logger = logging.getLogger(__name__)
_OPENAI_CONTEXT_MANAGEMENT_BETA = "context-management-2025-06-27"
_OPENAI_MULTI_AGENT_BETA = "responses_multi_agent=v1"
_OPENAI_MULTI_AGENT_ROOT_AGENT = "/root"
_OPENAI_WEB_SEARCH_SOURCES_INCLUDE = "web_search_call.action.sources"
_OPENAI_INPUT_TOKEN_COUNT_SUPPORTED_KEYS = frozenset(
    {
        "conversation",
        "extra_body",
        "extra_headers",
        "extra_query",
        "input",
        "instructions",
        "model",
        "parallel_tool_calls",
        "previous_response_id",
        "reasoning",
        "text",
        "timeout",
        "tool_choice",
        "tools",
        "truncation",
    }
)
_OPENAI_INPUT_TOKEN_COUNT_UNSUPPORTED_KEYS = frozenset(
    {
        "background",
        "compact_threshold",
        "config",
        "context_management",
        "include",
        "max_tool_calls",
        "max_completion_tokens",
        "max_output_tokens",
        "max_tokens",
        "messages",
        "prompt_cache_key",
        "prompt_cache_options",
        "prompt_cache_retention",
        "store",
        "stream",
        "temperature",
    }
)


def _safe_openai_model_dump(payload: Any, **kwargs: Any) -> Any:
    """
    Export SDK/Pydantic objects without surfacing serializer warnings to runtime logs.

    The installed OpenAI SDK schema can lag the wire payload used by Responses tools,
    so debug/normalization-only model dumps should not spam worker logs with
    `PydanticSerializationUnexpectedValue` warnings.
    """
    model_dump = getattr(payload, "model_dump", None)
    if not callable(model_dump):
        return normalize_openai_tool_definition(payload)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return normalize_openai_tool_definition(model_dump(**kwargs))


@dataclass(slots=True)
class _ResponsesRequestPlan:
    request_kwargs: dict[str, Any]
    previous_response_id: str | None
    uses_incremental_input: bool


class OpenAIProviderResponsesMixin:
    def _build_thinking_content_part(
        self,
        reasoning_item: Any,
        *,
        response_id: str | None = None,
    ) -> dict[str, Any] | None:
        summary_text = self._extract_reasoning_summary(reasoning_item)
        raw_summary = self._get_attr_or_item(reasoning_item, "summary")
        encrypted_content = self._get_attr_or_item(reasoning_item, "encrypted_content")
        reasoning_id = self._get_attr_or_item(reasoning_item, "id") or self._get_attr_or_item(reasoning_item, "item_id")
        status = self._get_attr_or_item(reasoning_item, "status")

        part: dict[str, Any] = {
            "type": "thinking",
            # native tool event와 동일한 provider 해석을 사용한다. 하드코딩
            # "openai"는 grok/kimi 등 OpenAI-호환 프로바이더의 thinking 귀속을
            # 오염시킨다 (라이브 이벤트의 provider 태그도 이 값으로 덮인다).
            "provider": self._native_provider_name(),
            "openai_input_item_type": "reasoning",
        }
        if isinstance(summary_text, str) and summary_text.strip():
            part["thinking"] = summary_text.strip()
        if raw_summary not in (None, "", []):
            part["summary"] = to_json_compatible(raw_summary)
        if isinstance(encrypted_content, str) and encrypted_content:
            part["encrypted_content"] = encrypted_content
        if isinstance(reasoning_id, str) and reasoning_id.strip():
            part["id"] = reasoning_id.strip()
        if isinstance(response_id, str) and response_id.strip():
            part["openai_response_id"] = response_id.strip()
        if isinstance(status, str) and status.strip():
            part["status"] = status.strip()

        if len(part) == 3:
            return None
        return part

    def _build_compaction_content_part(self, item: Any) -> dict[str, Any] | None:
        """서버측 컨텍스트 압축 아이템을 durable 파트로 승격한다.

        `encrypted_content`는 opaque blob이므로 파싱·수정 없이 원문 그대로
        보존한다. 저장 형태를 Responses 입력 계약(`_normalize_compaction_input`)
        과 동일하게 두어, store=false stateless replay에서 새 변환 없이 그대로
        되돌아가게 한다. `encrypted_content`가 없는 아이템은 replay가 불가능하므로
        지어내지 않고 버린다.
        """
        encrypted_content = self._get_attr_or_item(item, "encrypted_content")
        if not isinstance(encrypted_content, str) or not encrypted_content:
            logger.warning(
                "[OpenAI] Dropping Responses compaction item without encrypted_content; "
                "it cannot be replayed and must not be fabricated"
            )
            return None

        part: dict[str, Any] = {
            "type": "compaction",
            # xAI 등 OpenAI-호환 백엔드도 compaction을 내므로 thinking과 동일하게
            # provider 귀속을 명시한다.
            "provider": self._native_provider_name(),
            "openai_input_item_type": "compaction",
            "encrypted_content": encrypted_content,
        }
        compaction_id = self._get_attr_or_item(item, "id")
        if isinstance(compaction_id, str) and compaction_id.strip():
            part["id"] = compaction_id.strip()
        return part

    @staticmethod
    def _build_tool_use_content_part(tool_call: dict[str, Any]) -> dict[str, Any]:
        part = {
            "type": ContentPartType.TOOL_USE.value,
            "name": tool_call.get("name") or "unknown_function",
            "input": tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {},
        }
        tool_call_id = tool_call.get("id")
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            part["id"] = tool_call_id.strip()
        # GPT-5.6 Programmatic Tool Calling: program-issued function call의
        # caller 링크는 replay/continuation에서 변경 없이 되돌려줘야 한다.
        caller = tool_call.get("caller")
        if caller:
            part["caller"] = caller
        return part

    def _build_message_replay_content_fields(self, message_item: Any) -> dict[str, str]:
        phase = self._get_attr_or_item(message_item, "phase")
        if not isinstance(phase, str) or not phase.strip():
            return {}

        fields = {
            "openai_input_item_type": "message",
            "openai_message_phase": phase.strip(),
        }
        for source_key, target_key in (
            ("id", "openai_message_id"),
            ("status", "openai_message_status"),
        ):
            value = self._get_attr_or_item(message_item, source_key)
            if isinstance(value, str) and value.strip():
                fields[target_key] = value.strip()
        return fields

    def _is_non_user_visible_responses_message_item(self, message_item: Any) -> bool:
        """Return true for Responses message items that are provider analysis/reasoning, not final assistant text."""
        for key in ("phase", "channel", "recipient"):
            value = self._get_attr_or_item(message_item, key)
            if not isinstance(value, str):
                continue
            normalized = value.strip().lower()
            if normalized in {"analysis", "reasoning", "thought", "scratchpad"}:
                return True
        return False

    @staticmethod
    def _is_thinking_content_part(part: Any) -> bool:
        return isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "thinking"

    @staticmethod
    def _assistant_content_part_dedupe_key(part: dict[str, Any]) -> tuple[str, str] | None:
        part_type = str(part.get("type") or "").strip().lower()
        for key in ("id", "call_id", "tool_call_id"):
            value = part.get(key)
            if isinstance(value, str) and value.strip():
                return (part_type or "part", f"{key}:{value.strip()}")

        if part_type == "thinking":
            encrypted_content = part.get("encrypted_content")
            if isinstance(encrypted_content, str) and encrypted_content.strip():
                return ("thinking", f"encrypted:{encrypted_content.strip()}")
            thinking = part.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                return ("thinking", f"text:{thinking.strip()}")
            summary = part.get("summary")
            if summary not in (None, "", []):
                summary_signature = json.dumps(to_json_compatible(summary), sort_keys=True, ensure_ascii=False)
                return ("thinking", f"summary:{summary_signature}")

        return None

    @classmethod
    def _dedupe_assistant_content_parts(cls, content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for part in content_parts:
            key = cls._assistant_content_part_dedupe_key(part)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            deduped.append(part)
        return deduped

    @classmethod
    def _normalize_assistant_content_part_order(cls, content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Reasoning summaries are logical pre-output assistant state even if the API lists them late."""
        seen_non_thinking = False
        has_late_thinking = False
        for part in content_parts:
            if cls._is_thinking_content_part(part):
                if seen_non_thinking:
                    has_late_thinking = True
                    break
                continue
            seen_non_thinking = True

        if not has_late_thinking:
            return content_parts

        thinking_parts = [part for part in content_parts if cls._is_thinking_content_part(part)]
        non_thinking_parts = [part for part in content_parts if not cls._is_thinking_content_part(part)]
        return [*thinking_parts, *non_thinking_parts]

    @classmethod
    def _finalize_assistant_content_parts(cls, content_parts: list[str | dict[str, Any]]) -> str | list[dict[str, Any]]:
        has_structured_part = any(isinstance(part, dict) for part in content_parts)
        if not has_structured_part:
            return "".join(part for part in content_parts if isinstance(part, str))

        finalized_parts: list[dict[str, Any]] = []
        for part in content_parts:
            if isinstance(part, dict):
                finalized_parts.append(part)
                continue
            if isinstance(part, str) and part:
                finalized_parts.append({"type": "text", "text": part})
        return cls._normalize_assistant_content_part_order(cls._dedupe_assistant_content_parts(finalized_parts))

    def _native_provider_name(self) -> str:
        return resolve_openai_compatible_provider_name(self)

    def _merge_responses_extra_body(self, request_kwargs: dict[str, Any], extra_body: dict[str, Any]) -> None:
        """Merge raw passthrough fields into extra_body without losing existing overrides."""
        if not extra_body:
            return

        merged_extra_body = {}
        existing_extra_body = request_kwargs.get("extra_body")
        if isinstance(existing_extra_body, dict):
            merged_extra_body.update(clone_json_value(existing_extra_body))

        for key, value in extra_body.items():
            merged_extra_body[key] = clone_json_value(value)

        request_kwargs["extra_body"] = merged_extra_body

    def _hoist_responses_sdk_passthrough_fields(self, request_kwargs: dict[str, Any]) -> None:
        """
        Preserve raw Responses payload fields via extra_body.

        The installed openai-python typed `tools`/`tool_choice` surface can lag the
        deployed Responses API tool matrix. Hoisting these fields avoids SDK-side
        serializer warnings while preserving the wire payload we want to send.
        """
        passthrough_body: dict[str, Any] = {}

        tools = request_kwargs.pop("tools", None)
        if tools is not None:
            if isinstance(tools, list):
                passthrough_body["tools"] = [normalize_openai_tool_definition(tool) for tool in tools]
            else:
                passthrough_body["tools"] = clone_json_value(tools)

        tool_choice = request_kwargs.get("tool_choice")
        if isinstance(tool_choice, dict):
            passthrough_body["tool_choice"] = clone_json_value(tool_choice)
            request_kwargs.pop("tool_choice", None)

        # Installed openai SDK (2.26.0) has no `background_options` parameter;
        # carry it on the wire through extra_body so the call surface stays valid.
        background_options = request_kwargs.pop("background_options", None)
        if isinstance(background_options, dict) and background_options:
            passthrough_body["background_options"] = clone_json_value(background_options)

        self._merge_responses_extra_body(request_kwargs, passthrough_body)

    def _normalize_responses_tooling_request_kwargs(self, request_kwargs: dict[str, Any]) -> None:
        """Normalize and hoist Responses tool fields before any SDK serialization surface."""
        tools = request_kwargs.get("tools")
        if tools:
            request_kwargs["tools"] = self._normalize_responses_tool_payload(
                tools,
                source="request tools",
            )

        extra_body = request_kwargs.get("extra_body")
        if isinstance(extra_body, dict) and "tools" in extra_body:
            normalized_extra_body = clone_json_value(extra_body)
            normalized_extra_body["tools"] = self._normalize_responses_tool_payload(
                extra_body.get("tools"),
                source="responses extra_body.tools",
            )
            request_kwargs["extra_body"] = normalized_extra_body

        tool_choice = request_kwargs.get("tool_choice")
        normalized_tool_choice = normalize_openai_tool_definition(tool_choice)
        if isinstance(normalized_tool_choice, dict):
            if normalized_tool_choice.get("type") == "function":
                if "function" in normalized_tool_choice and "name" not in normalized_tool_choice:
                    fn_name = normalized_tool_choice.get("function", {}).get("name")
                    if fn_name:
                        normalized_tool_choice = {"type": "function", "name": fn_name}
            request_kwargs["tool_choice"] = normalized_tool_choice

        self._hoist_responses_sdk_passthrough_fields(request_kwargs)

    def _normalize_responses_tool_payload(self, raw_tools: Any, *, source: str) -> list[dict[str, Any]]:
        normalized_tools = normalize_openai_tool_definition(raw_tools)
        if not isinstance(normalized_tools, list):
            raise ValueError(f"OpenAI {source} must be a list of tool definitions")
        return self._convert_tools_for_responses_api(normalized_tools)

    @staticmethod
    def _tools_contain_legacy_computer_preview(raw_tools: Any) -> bool:
        if not isinstance(raw_tools, list):
            return False
        for raw_tool in raw_tools:
            if not isinstance(raw_tool, dict):
                continue
            if raw_tool.get("type") == "computer_use_preview":
                return True
        return False

    def _apply_computer_tool_request_defaults(self, request_kwargs: dict[str, Any]) -> None:
        tools = request_kwargs.get("tools")
        if not self._tools_contain_legacy_computer_preview(tools):
            extra_body = request_kwargs.get("extra_body")
            if isinstance(extra_body, dict):
                tools = extra_body.get("tools")
        if not self._tools_contain_legacy_computer_preview(tools):
            return

        # The deprecated computer-use-preview surface requires truncation=auto.
        # The GA `computer` tool on GPT-5.5/GPT-5.4 does not require this, so preserve the
        # caller's default policy unless the legacy preview wire type is used.
        if "truncation" not in request_kwargs:
            request_kwargs["truncation"] = "auto"

    @staticmethod
    def _message_role(message: Any) -> str:
        if isinstance(message, dict):
            return str(message.get("role") or "").strip().lower()
        return str(getattr(message, "role", "") or "").strip().lower()

    @staticmethod
    def _message_content(message: Any) -> Any:
        if isinstance(message, dict):
            return message.get("content")
        return getattr(message, "content", None)

    def _request_uses_structured_tool_content(self, messages: list[Any] | None) -> bool:
        if not isinstance(messages, list):
            return False

        for message in messages:
            if self._message_role(message) != "tool":
                continue
            content = self._message_content(message)
            if content is None or isinstance(content, str):
                continue
            return True

        return False

    def _resolve_responses_api_mode(self) -> str:
        if not isinstance(self.config, dict):
            return "responses"

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("mode"),
            self.config.get("responses_mode"),
            nested_config.get("responses_mode"),
        ):
            if not isinstance(candidate, str):
                continue
            normalized = candidate.strip().lower()
            if normalized in {"responses", "chat", "auto"}:
                return normalized
            if normalized:
                logger.warning(
                    "[OpenAI] Ignoring unsupported responses mode '%s' (expected responses|chat|auto)",
                    candidate,
                )

        return "responses"

    def _should_use_responses_api(self, messages: list[Any] | None = None) -> bool:
        """Resolve the transport surface for the OpenAI provider."""
        mode = self._resolve_responses_api_mode()
        if mode == "chat":
            return False
        if mode == "auto":
            return (
                OpenAICompatibility.is_responses_reasoning_family(self.model)
                or self._request_uses_structured_tool_content(messages)
            )
        return True

    def _responses_config(self) -> dict[str, Any]:
        if not isinstance(self.config, dict):
            return {}

        responses_cfg = self.config.get("responses")
        if isinstance(responses_cfg, dict):
            return responses_cfg

        nested_config = self.config.get("config")
        if isinstance(nested_config, dict):
            nested_responses_cfg = nested_config.get("responses")
            if isinstance(nested_responses_cfg, dict):
                return nested_responses_cfg

        return {}

    def _resolve_service_tier(self) -> str | None:
        """Normalize OpenAI request-level service tier selection."""
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("service_tier"),
            self.config.get("service_tier"),
            nested_config.get("service_tier"),
        ):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip().lower()
            if normalized in {"project_default", "omit"}:
                return None
            if normalized == "fast":
                return "priority"  # Official Fast alias; responses report priority.
            if normalized == "ultrafast" and not OpenAICompatibility.supports_ultrafast_tier(
                str(self.model or "")
            ):
                # GPT-6.3 Astra는 Ultrafast 미지원. 공식 migration guide는 fast 또는
                # tier 생략을 권고하므로, 거부될 tier를 보내지 않고 Standard로 수렴한다.
                logger.warning(
                    "[OpenAI] service_tier=ultrafast is not supported on model=%s; "
                    "falling back to Standard. Use fast/priority for lower latency.",
                    self.model,
                )
                return None
            if normalized in {"priority", "default", "ultrafast"}:
                return normalized
            logger.warning(
                "[OpenAI] Ignoring unsupported service_tier=%s "
                "(expected project_default, default, priority/fast, or ultrafast)",
                candidate,
            )

        return None

    def _get_attr_or_item(self, obj: Any, key: str, default: Any = None) -> Any:
        """Read an attribute or mapping entry in a defensive way."""
        if obj is None:
            return default
        if hasattr(obj, key):
            return getattr(obj, key)
        if isinstance(obj, dict):
            return obj.get(key, default)
        return default

    def _is_previous_response_context_miss_error(self, error: Exception) -> bool:
        """
        Return True when server-side Responses continuation state cannot be reused.

        This covers both orphan tool outputs (history mismatch) and stale or
        uncached `previous_response_id` references.
        """
        error_text = " ".join(
            part.strip()
            for part in (
                extract_error_message(error),
                str(error),
            )
            if isinstance(part, str) and part.strip()
        ).lower()

        if "no tool call found for function call output with call_id" in error_text:
            return True

        if "previous_response_not_found" in error_text:
            return True

        if "previous response with id" in error_text and "not found" in error_text:
            return True

        return "previous_response_id" in error_text and "not found" in error_text

    def _resolve_configured_store_flag(self) -> bool | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("store"),
            self.config.get("store"),
            nested_config.get("store"),
        ):
            if isinstance(candidate, bool):
                return candidate

        return None

    def _resolve_store_flag(self) -> bool:
        configured_store = self._resolve_configured_store_flag()
        return bool(configured_store) if configured_store is not None else False

    @staticmethod
    def _request_has_responses_tool_type(
        responses_kwargs: dict[str, Any], tool_type: str
    ) -> bool:
        raw_tool_collections: list[Any] = [responses_kwargs.get("tools")]
        extra_body = responses_kwargs.get("extra_body")
        if isinstance(extra_body, dict):
            raw_tool_collections.append(extra_body.get("tools"))

        for raw_tools in raw_tool_collections:
            if not isinstance(raw_tools, list):
                continue
            for raw_tool in raw_tools:
                normalized_tool = normalize_openai_tool_definition(raw_tool)
                if isinstance(normalized_tool, dict) and normalized_tool.get("type") == tool_type:
                    return True
        return False

    def _resolve_background_flag(self) -> bool | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("background"),
            self.config.get("background"),
            nested_config.get("background"),
        ):
            if isinstance(candidate, bool):
                return candidate

        return None

    def _resolve_background_options(self) -> dict[str, Any] | None:
        """Resolve ``background_options`` (e.g. completion_window) from config scopes."""
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("background_options"),
            self.config.get("background_options"),
            nested_config.get("background_options"),
        ):
            if isinstance(candidate, dict) and candidate:
                return clone_json_value(candidate)

        return None

    def _resolve_reasoning_mode_ultra(self) -> bool:
        """reasoning.mode=ultra → 멀티 에이전트 오케스트레이션 모드.

        Ultra는 reasoning.mode 와이어 값이 아니다. KAIT의 오케스트레이션 선택이며
        공식 Multi-agent beta 가용 모델에서만 켜진다.
        """
        if not isinstance(self.config, dict):
            return False
        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        raw_mode = None
        for scope in (self._responses_config(), self.config, nested_config):
            reasoning = scope.get("reasoning") if isinstance(scope, dict) else None
            if isinstance(reasoning, dict):
                candidate = reasoning.get("mode")
                if isinstance(candidate, str) and candidate.strip():
                    raw_mode = candidate.strip().lower()
                    break
        if raw_mode != "ultra":
            return False

        if not OpenAICompatibility.supports_reasoning_mode_ultra(str(self.model or "")):
            logger.warning(
                "[OpenAI] reasoning.mode=ultra (multi-agent orchestration) is only supported on "
                "GPT-5.6/GPT-6 Astra; dropping it for model=%s",
                self.model,
            )
            return False
        return True

    def _resolve_multi_agent_config(self) -> dict[str, Any] | None:
        """GPT-5.6/GPT-6 Astra Multi-agent(beta) request 설정을 정규화한다."""
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        raw_multi_agent = None
        for candidate in (
            self._responses_config().get("multi_agent"),
            self.config.get("multi_agent"),
            nested_config.get("multi_agent"),
        ):
            if isinstance(candidate, dict) and candidate:
                raw_multi_agent = candidate
                break

        ultra = self._resolve_reasoning_mode_ultra()
        if raw_multi_agent is None or raw_multi_agent.get("enabled") is not True:
            if not ultra:
                return None
            if raw_multi_agent is not None and raw_multi_agent.get("enabled") is False:
                logger.info(
                    "[OpenAI] reasoning.mode=ultra enables multi_agent even though "
                    "multi_agent.enabled=false was set; ultra is the orchestration selector"
                )
            raw_multi_agent = {"enabled": True}

        normalized: dict[str, Any] = {"enabled": True}
        max_concurrent_subagents = raw_multi_agent.get("max_concurrent_subagents")
        if (
            isinstance(max_concurrent_subagents, int)
            and not isinstance(max_concurrent_subagents, bool)
            and max_concurrent_subagents > 0
        ):
            normalized["max_concurrent_subagents"] = max_concurrent_subagents

        return normalized

    def _apply_multi_agent_request_contract(self, responses_kwargs: dict[str, Any]) -> None:
        """Multi-agent(beta) request shaping + 공식 제약 강제.

        - GPT-5.6/GPT-6 Astra에서만 전송한다 (beta 가용 모델 게이팅).
        - extra_body.multi_agent + OpenAI-Beta: responses_multi_agent=v1 헤더로
          전송한다 (로컬 pinned SDK에 beta.responses 표면이 없어 raw HTTP 계약 사용).
        - 공식 제약: reasoning.summary / max_tool_calls는 Multi-agent와 함께
          지원되지 않으므로 warning과 함께 제거한다.
        """
        multi_agent = self._resolve_multi_agent_config()
        if not multi_agent:
            return

        if not OpenAICompatibility.supports_gpt56_api_capabilities(str(self.model or "")):
            logger.warning(
                "[OpenAI] multi_agent(beta) is only supported on GPT-5.6/GPT-6 Astra; dropping it for model=%s",
                self.model,
            )
            return

        self._merge_responses_extra_body(responses_kwargs, {"multi_agent": multi_agent})
        self._append_openai_beta_header_token(responses_kwargs, _OPENAI_MULTI_AGENT_BETA)

        if "max_tool_calls" in responses_kwargs:
            removed_max_tool_calls = responses_kwargs.pop("max_tool_calls")
            logger.warning(
                "[OpenAI] max_tool_calls=%s is not supported with multi_agent; dropping it",
                removed_max_tool_calls,
            )

        reasoning_payload = responses_kwargs.get("reasoning")
        if isinstance(reasoning_payload, dict) and "summary" in reasoning_payload:
            reasoning_payload = dict(reasoning_payload)
            reasoning_payload.pop("summary", None)
            responses_kwargs["reasoning"] = reasoning_payload
            logger.info("[OpenAI] reasoning.summary is not supported with multi_agent; dropping it")

    def _strip_prompt_cache_breakpoints_for_unsupported_models(
        self, responses_kwargs: dict[str, Any]
    ) -> None:
        """GPT-5.6/GPT-6 Astra 외 모델은 prompt_cache_breakpoint를 400으로 거부한다.

        marker는 formatter가 부착한 요청-shape이므로, 모델 게이팅은 provider가
        수행한다 (compatibility 게이팅 원칙과 동일).
        """
        if OpenAICompatibility.supports_gpt56_api_capabilities(str(self.model or "")):
            return

        input_items = responses_kwargs.get("input")
        if not isinstance(input_items, list):
            return

        stripped_count = 0
        for item in input_items:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, dict) and "prompt_cache_breakpoint" in part:
                    part.pop("prompt_cache_breakpoint", None)
                    stripped_count += 1

        if stripped_count:
            logger.warning(
                "[OpenAI] Stripped %d prompt_cache_breakpoint marker(s): "
                "explicit cache breakpoints require GPT-5.6/GPT-6 Astra (model=%s)",
                stripped_count,
                self.model,
            )

    @staticmethod
    def _extract_item_agent_name(get_attr_or_item: Any, item: Any) -> str | None:
        agent = get_attr_or_item(item, "agent")
        if agent is None:
            return None
        agent_name = get_attr_or_item(agent, "agent_name")
        if isinstance(agent_name, str) and agent_name.strip():
            return agent_name.strip()
        return None

    def _resolve_item_agent_name(self, item: Any) -> str | None:
        return self._extract_item_agent_name(self._get_attr_or_item, item)

    def _is_subagent_attributed_item(self, item: Any) -> bool:
        """Multi-agent에서 /root가 아닌 agent에 귀속된 item인지 확인."""
        agent_name = self._resolve_item_agent_name(item)
        return bool(agent_name) and agent_name != _OPENAI_MULTI_AGENT_ROOT_AGENT

    def _is_commentary_responses_message_item(self, item: Any) -> bool:
        """Responses commentary는 attribution과 무관한 사용자 가시 intermediate message다."""
        phase = self._get_attr_or_item(item, "phase")
        return isinstance(phase, str) and phase.strip().lower() == "commentary"

    def _resolve_conversation_handle(self) -> str | dict[str, Any] | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("conversation"),
            self.config.get("conversation"),
            nested_config.get("conversation"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
            if isinstance(candidate, dict) and candidate:
                return clone_json_value(candidate)

        return None

    def _resolve_context_management(self) -> dict[str, Any] | list[dict[str, Any]] | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("context_management"),
            self.config.get("context_management"),
            nested_config.get("context_management"),
        ):
            if isinstance(candidate, dict) and candidate:
                return clone_json_value(candidate)
            if isinstance(candidate, list) and candidate:
                return clone_json_value(candidate)

        return None

    def _resolve_compact_threshold(self) -> str | int | float | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("compact_threshold"),
            self.config.get("compact_threshold"),
            nested_config.get("compact_threshold"),
        ):
            if isinstance(candidate, bool) or candidate is None:
                continue
            if isinstance(candidate, (int, float)):
                return candidate
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

        return None

    def _resolve_responses_include(self) -> str | list[str] | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("include"),
            self.config.get("include"),
            nested_config.get("include"),
        ):
            if isinstance(candidate, str):
                normalized = candidate.strip()
                if normalized:
                    return normalized
            if isinstance(candidate, list):
                return clone_json_value(candidate)

        return None

    @staticmethod
    def _normalize_include_tokens(raw_include: Any) -> tuple[list[str], str | list[str] | None]:
        tokens: list[str] = []
        original: str | list[str] | None = None

        if isinstance(raw_include, str):
            normalized = raw_include.strip()
            if normalized:
                tokens.append(normalized)
                original = normalized
            return tokens, original

        if isinstance(raw_include, list):
            original_list: list[str] = []
            for item in raw_include:
                if not isinstance(item, str):
                    continue
                normalized = item.strip()
                if not normalized:
                    continue
                if normalized not in tokens:
                    tokens.append(normalized)
                original_list.append(normalized)
            original = original_list
            return tokens, original

        return tokens, original

    def _requires_reasoning_encrypted_content_include(self, responses_kwargs: dict[str, Any]) -> bool:
        if responses_kwargs.get("store") is not False:
            return False

        model_name = responses_kwargs.get("model")
        if not isinstance(model_name, str) or not model_name.strip():
            model_name = self.model

        return OpenAICompatibility.is_responses_reasoning_family(model_name)

    def _ensure_reasoning_encrypted_content_include(self, responses_kwargs: dict[str, Any]) -> None:
        if not self._requires_reasoning_encrypted_content_include(responses_kwargs):
            return

        include_tokens, original_include = self._normalize_include_tokens(responses_kwargs.get("include"))
        required_token = "reasoning.encrypted_content"
        if required_token not in include_tokens:
            include_tokens.append(required_token)

        if isinstance(original_include, str) and len(include_tokens) == 1:
            responses_kwargs["include"] = include_tokens[0]
        else:
            responses_kwargs["include"] = include_tokens

    def _strip_model_unsupported_include_tokens(self, responses_kwargs: dict[str, Any]) -> None:
        strip_model_unsupported_include_tokens(
            responses_kwargs,
            default_model=str(self.model or ""),
            normalize_include_tokens=self._normalize_include_tokens,
        )

    def _coerce_usage_int(self, value: Any, default: int = 0) -> int:
        if value is None or isinstance(value, bool):
            return default
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if math.isfinite(value) else default
        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                try:
                    return int(float(normalized))
                except (ValueError, OverflowError):
                    return default
        return default

    def _extract_response_usage_raw(self, usage: Any) -> dict[str, Any]:
        input_tokens = self._get_attr_or_item(usage, "input_tokens", None)
        if input_tokens is None:
            input_tokens = self._get_attr_or_item(usage, "prompt_tokens", None)

        output_tokens = self._get_attr_or_item(usage, "output_tokens", None)
        if output_tokens is None:
            output_tokens = self._get_attr_or_item(usage, "completion_tokens", None)

        input_details = self._get_attr_or_item(usage, "input_tokens_details")
        if not input_details:
            input_details = self._get_attr_or_item(usage, "prompt_tokens_details")

        output_details = self._get_attr_or_item(usage, "output_tokens_details")
        if not output_details:
            output_details = self._get_attr_or_item(usage, "completion_tokens_details")

        raw = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": self._get_attr_or_item(usage, "total_tokens", None),
            "cached_tokens": (
                self._get_attr_or_item(input_details, "cached_tokens", None) if input_details else None
            ),
            "cache_write_tokens": (
                self._get_attr_or_item(input_details, "cache_write_tokens", None) if input_details else None
            ),
            "reasoning_tokens": (
                self._get_attr_or_item(output_details, "reasoning_tokens", None) if output_details else None
            ),
        }
        # ``audio_tokens`` is reported only when the request carried audio. It is
        # added to the raw dict only when the provider actually sent it: a None
        # here would be recorded as an unknown bucket instead of an absent one,
        # and the reporting payload exists precisely to keep those two apart.
        audio_tokens = (
            self._get_attr_or_item(input_details, "audio_tokens", None) if input_details else None
        )
        if audio_tokens is not None:
            raw["audio_tokens"] = audio_tokens
        return raw

    def _response_usage_reporting(self, usage: Any) -> dict[str, Any] | None:
        raw = self._extract_response_usage_raw(usage)
        derived_fields = ("total_tokens",) if raw.get("total_tokens") is None else ()
        return build_usage_reporting_payload(raw, derived_fields=derived_fields)

    def _normalize_response_usage(self, usage: Any) -> dict[str, int]:
        if not usage:
            return {}

        raw = self._extract_response_usage_raw(usage)
        input_tokens_int = self._coerce_usage_int(raw.get("input_tokens"))
        output_tokens_int = self._coerce_usage_int(raw.get("output_tokens"))

        total_tokens = raw.get("total_tokens")
        total_tokens_int = (
            self._coerce_usage_int(total_tokens)
            if total_tokens is not None
            else input_tokens_int + output_tokens_int
        )

        cached_tokens = self._coerce_usage_int(raw.get("cached_tokens"))
        # GPT-5.6+: cache write는 uncached input의 1.25배로 과금되고
        # cache_write_tokens로 보고된다. 회계/대시보드가 net cost를 판단할 수
        # 있게 함께 노출한다.
        cache_write_tokens = self._coerce_usage_int(raw.get("cache_write_tokens"))
        reasoning_tokens = self._coerce_usage_int(raw.get("reasoning_tokens"))
        audio_tokens = self._coerce_usage_int(raw.get("audio_tokens"))

        normalized = {
            "input_tokens": input_tokens_int,
            "output_tokens": output_tokens_int,
            "total_tokens": total_tokens_int,
            "cached_tokens": cached_tokens,
        }
        if cache_write_tokens:
            normalized["cache_write_tokens"] = cache_write_tokens
        if reasoning_tokens:
            normalized["reasoning_tokens"] = reasoning_tokens
        if audio_tokens:
            normalized["audio_tokens"] = audio_tokens
        return normalized

    def _resolve_web_search_include_sources_enabled(self) -> bool:
        if not isinstance(self.config, dict):
            return True

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}
        scopes = (self._responses_config(), nested_config, self.config)

        for scope in scopes:
            if not isinstance(scope, dict):
                continue
            web_search_config = scope.get("web_search")
            if isinstance(web_search_config, dict):
                for key in ("include_sources", "debug_sources"):
                    resolved = coerce_bool_value(web_search_config.get(key), default=None)
                    if resolved is not None:
                        return resolved
            for key in (
                "web_search_include_sources",
                "openai_web_search_include_sources",
                "include_web_search_sources",
            ):
                resolved = coerce_bool_value(scope.get(key), default=None)
                if resolved is not None:
                    return resolved

        return True

    def _ensure_web_search_sources_include(self, responses_kwargs: dict[str, Any]) -> None:
        if not self._request_has_responses_tool_type(responses_kwargs, "web_search"):
            return
        if not self._resolve_web_search_include_sources_enabled():
            return

        include_tokens, original_include = self._normalize_include_tokens(responses_kwargs.get("include"))
        if _OPENAI_WEB_SEARCH_SOURCES_INCLUDE not in include_tokens:
            include_tokens.append(_OPENAI_WEB_SEARCH_SOURCES_INCLUDE)

        if isinstance(original_include, str) and len(include_tokens) == 1:
            responses_kwargs["include"] = include_tokens[0]
        else:
            responses_kwargs["include"] = include_tokens

    def _resolve_max_tool_calls(self) -> int | None:
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            self._responses_config().get("max_tool_calls"),
            self.config.get("max_tool_calls"),
            nested_config.get("max_tool_calls"),
        ):
            if isinstance(candidate, bool):
                continue
            if isinstance(candidate, int) and candidate > 0:
                return candidate

        return None

    def _observe_pricing_conditions(self) -> dict[str, Any]:
        """Record the priced properties of the request this client just sent.

        Two independent properties, observed by different means:

        * ``service_tier`` decides the rate on EVERY modeled model (Fast is priced per
          model in contracts/service_tier.py), and it is chosen by this client's own
          config — not by the host it talks to. It must therefore be recorded even when
          a base_url is configured, which is the normal case for a gateway or a
          self-hosted endpoint. Dropping it there would price a Fast request at the
          Standard reference rate, i.e. understate real spend. No tier selected means
          the card's Standard row, which is what the request is actually billed at.

        * ``regional_uplift_10pct`` is charged on "regional processing (data
          residency) endpoints". Those are distinct hosts, so the route this client was
          built for decides it. An unconfigured base_url means one of the two global
          defaults — ``api.openai.com`` here, or the Codex backend for the OAuth
          provider that inherits this mixin — and neither is a residency endpoint. A
          configured base_url may be any of them, or a gateway this code cannot
          classify, so that observation is withheld rather than guessed and the
          surcharge stays unproven.
        """

        observed: dict[str, Any] = {
            # This path never uses the Batch API, so no batch discount applies.
            "batch": False,
            "service_tier": self._resolve_service_tier() or "standard",
        }
        # The cache-write column is priced per retention window: the default 30m window
        # costs 1x and extended retention costs 2x. Record only what this client will
        # actually send, read back through the same normalizer that builds the request
        # kwargs, so the priced window and the sent window cannot drift apart. No
        # configured option means the default window, which is what the card bills.
        cache_options = OpenAICompatibility._resolve_prompt_cache_options(self.config)
        configured_ttl = cache_options.get("ttl") if isinstance(cache_options, dict) else None
        if isinstance(configured_ttl, str) and configured_ttl.strip():
            observed["cache_ttl"] = configured_ttl.strip()
        else:
            # prompt_cache_retention is the older spelling of the same choice. GPT-5.6/
            # GPT-6 Astra drop it before sending, so those requests really do fall back
            # to the default window. Other models send it as-is, and a 24h window is NOT
            # the 30m column this engine prices — record it so the contract fails closed
            # rather than certifying the default write rate against a longer window.
            legacy_retention = OpenAICompatibility._resolve_prompt_cache_retention(self.config)
            drops_legacy = OpenAICompatibility.supports_gpt56_api_capabilities(
                str(self.model or "")
            )
            if legacy_retention and legacy_retention != "in-memory" and not drops_legacy:
                observed["cache_ttl"] = legacy_retention
            else:
                observed["cache_ttl"] = "30m"
        if self._extract_base_url() is None:
            observed["regional_uplift_10pct"] = False
        return normalize_request_conditions(observed, provider="openai")

    def _apply_responses_request_defaults(self, responses_kwargs: dict[str, Any]) -> None:
        if "service_tier" not in responses_kwargs:
            service_tier = self._resolve_service_tier()
            if service_tier is not None:
                responses_kwargs["service_tier"] = service_tier

        if "background" not in responses_kwargs:
            background_flag = self._resolve_background_flag()
            if background_flag is not None:
                responses_kwargs["background"] = background_flag

        if "background_options" not in responses_kwargs:
            background_options = self._resolve_background_options()
            if background_options is not None:
                responses_kwargs["background_options"] = background_options

        if "store" not in responses_kwargs:
            configured_store = self._resolve_configured_store_flag()
            if configured_store is not None:
                responses_kwargs["store"] = configured_store
            elif self._request_has_responses_tool_type(responses_kwargs, "image_generation"):
                responses_kwargs["store"] = True
            else:
                responses_kwargs["store"] = False

        if "conversation" not in responses_kwargs:
            conversation_handle = self._resolve_conversation_handle()
            if conversation_handle is not None:
                responses_kwargs["conversation"] = conversation_handle

        if "context_management" not in responses_kwargs:
            context_management = self._resolve_context_management()
            if context_management:
                responses_kwargs["context_management"] = context_management

        if "compact_threshold" not in responses_kwargs:
            compact_threshold = self._resolve_compact_threshold()
            if compact_threshold is not None:
                responses_kwargs["compact_threshold"] = compact_threshold

        if "include" not in responses_kwargs:
            include = self._resolve_responses_include()
            if include is not None:
                responses_kwargs["include"] = include

        self._ensure_web_search_sources_include(responses_kwargs)

        if "max_tool_calls" not in responses_kwargs:
            max_tool_calls = self._resolve_max_tool_calls()
            if max_tool_calls is not None:
                responses_kwargs["max_tool_calls"] = max_tool_calls

        self._ensure_reasoning_encrypted_content_include(responses_kwargs)
        self._strip_model_unsupported_include_tokens(responses_kwargs)

    @staticmethod
    def _split_openai_beta_tokens(raw_value: Any) -> list[str]:
        if not isinstance(raw_value, str):
            return []

        normalized_tokens: list[str] = []
        for token in raw_value.split(","):
            normalized = token.strip()
            if normalized and normalized not in normalized_tokens:
                normalized_tokens.append(normalized)
        return normalized_tokens

    def _append_openai_beta_header_token(self, responses_kwargs: dict[str, Any], beta_token: str) -> None:
        raw_headers = responses_kwargs.get("extra_headers")
        if raw_headers is None:
            headers: dict[str, Any] = {}
        elif isinstance(raw_headers, dict):
            headers = clone_json_value(raw_headers)
        else:
            return

        existing_header_key = next(
            (key for key in headers if isinstance(key, str) and key.lower() == "openai-beta"),
            "OpenAI-Beta",
        )
        existing_tokens = self._split_openai_beta_tokens(headers.get(existing_header_key))
        if beta_token not in existing_tokens:
            existing_tokens.append(beta_token)
        headers[existing_header_key] = ",".join(existing_tokens)
        responses_kwargs["extra_headers"] = headers

    def _apply_context_management_beta_header(self, responses_kwargs: dict[str, Any]) -> None:
        if not responses_kwargs.get("context_management"):
            return
        self._append_openai_beta_header_token(responses_kwargs, _OPENAI_CONTEXT_MANAGEMENT_BETA)

    def _should_use_previous_response_id(self, messages: list[dict[str, Any]] | None) -> bool:
        """Decide whether previous_response_id optimization is safe for this request."""
        previous_response_id = self._normalize_previous_response_id(self.config.get("previous_response_id"))
        return self._can_use_previous_response_id(
            messages,
            previous_response_id=previous_response_id,
            require_config_opt_in=True,
            store=self._resolve_store_flag(),
            conversation=self._resolve_conversation_handle(),
        )

    @staticmethod
    def _normalize_previous_response_id(raw_value: Any) -> str | None:
        if not isinstance(raw_value, str):
            return None
        normalized = raw_value.strip()
        return normalized or None

    def _can_use_previous_response_id(
        self,
        messages: list[dict[str, Any]] | None,
        *,
        previous_response_id: str | None,
        require_config_opt_in: bool,
        store: bool | None,
        conversation: str | dict[str, Any] | None,
        allow_incremental_function_outputs: bool = False,
    ) -> bool:
        if not previous_response_id:
            return False
        if self.config.get("disable_previous_response_id"):
            logger.info("[OpenAI] previous_response_id optimization explicitly disabled by config.")
            return False
        if store is False:
            logger.info("[OpenAI] previous_response_id optimization disabled because store=false.")
            return False
        if conversation is not None:
            logger.info("[OpenAI] previous_response_id optimization disabled because conversation state is active.")
            return False
        if require_config_opt_in and not self.config.get("enable_previous_response_id_optimization", False):
            logger.debug(
                "[OpenAI] previous_response_id optimization disabled by default "
                "(set enable_previous_response_id_optimization=true to opt in)."
            )
            return False

        # Tool outputs after the latest assistant boundary are valid incremental
        # Responses input only when the selected response id came from the current
        # request/message provenance. A config-only id may be stale, so retain the
        # conservative call_id-integrity block for that fallback.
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
            if message.get("role") == "tool" and not allow_incremental_function_outputs:
                logger.info(
                    "[OpenAI] New tool result detected after latest assistant boundary without "
                    "message-derived response provenance. Disabling previous_response_id for "
                    "call_id integrity."
                )
                return False
        return True

    @staticmethod
    def _is_responses_direct_input_item(message: Any) -> bool:
        if not isinstance(message, dict):
            return False
        return message.get("type") in {
            "mcp_approval_response",
            "shell_call_output",
            "computer_call_output",
            "tool_search_output",
            "apply_patch_call_output",
            "code_interpreter_call",
            "image_generation_call",
            "program",
            "compaction",
            "multi_agent_call",
            "multi_agent_call_output",
            "agent_message",
            *PERSISTENT_DIRECT_INPUT_TYPES,
        }

    @staticmethod
    def _extract_incremental_assistant_image_context(
        message: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return None
        content = message.get("content")
        if not isinstance(content, list):
            return None

        image_parts: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {"image_url", "image", "input_image"}:
                image_parts.append(part)

        if not image_parts:
            return None
        return {"role": "assistant", "content": image_parts}

    @classmethod
    def _is_incremental_assistant_image_context(cls, message: Any) -> bool:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return False
        content = message.get("content")
        if not isinstance(content, list) or not content:
            return False
        return all(
            isinstance(part, dict)
            and str(part.get("type") or "").strip().lower()
            in {"image_url", "image", "input_image"}
            for part in content
        )

    def _build_incremental_responses_input_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        input_messages = []

        system_messages = [m for m in messages if m.get("role") == "system"]
        if system_messages:
            input_messages.extend(system_messages)

        non_system_messages = [m for m in messages if m.get("role") != "system"]
        last_assistant_idx = -1
        for i, m in enumerate(non_system_messages):
            if m.get("role") == "assistant":
                last_assistant_idx = i

        start_idx = last_assistant_idx + 1
        new_inputs: list[dict[str, Any]] = []
        if last_assistant_idx >= 0:
            # With previous_response_id we normally send only post-assistant deltas.
            # That optimization accidentally erased the latest assistant-generated
            # image from the local multimodal control plane, so the next prompt
            # could not be turned into an edit-capable input_image. Preserve only
            # image parts from the last assistant boundary; formatter will queue
            # them onto the following user message without replaying old text/tool
            # history or synthesizing image_generation_call ids.
            image_context = self._extract_incremental_assistant_image_context(
                non_system_messages[last_assistant_idx]
            )
            if image_context is not None:
                new_inputs.append(image_context)
        new_inputs.extend(non_system_messages[start_idx:])

        valid_new_inputs = [
            m
            for m in new_inputs
            if (
                isinstance(m, dict)
                and (
                    m.get("role") in ("user", "tool")
                    or self._is_incremental_assistant_image_context(m)
                    or self._is_responses_direct_input_item(m)
                )
            )
        ]

        if valid_new_inputs:
            logger.debug(
                "[OpenAI] Adding %d incremental Responses inputs (roles/types: %s)",
                len(valid_new_inputs),
                [m.get("role") or m.get("type") for m in valid_new_inputs],
            )
            input_messages.extend(valid_new_inputs)

        return input_messages

    def _force_responses_input_image_jpeg(self) -> bool:
        return True

    def _build_responses_request_plan(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> _ResponsesRequestPlan:
        request_kwargs = kwargs.copy()
        request_disables_previous_response_id = bool(
            request_kwargs.pop("disable_previous_response_id", False)
        )
        self._apply_responses_request_defaults(request_kwargs)

        messages = request_kwargs.pop("messages", None)
        previous_persistent_deadline = self._resolve_previous_persistent_deadline(messages)
        if previous_persistent_deadline:
            request_kwargs.setdefault("_persistent_previous_deadline", previous_persistent_deadline)
        explicit_previous_response_id = self._normalize_previous_response_id(request_kwargs.get("previous_response_id"))
        config_previous_response_id = self._normalize_previous_response_id(self.config.get("previous_response_id"))
        effective_store = request_kwargs.get("store")
        effective_conversation = request_kwargs.get("conversation")

        previous_response_id = None
        if allow_previous_response_id and not request_disables_previous_response_id:
            if self._can_use_previous_response_id(
                messages,
                previous_response_id=explicit_previous_response_id,
                require_config_opt_in=False,
                store=effective_store,
                conversation=effective_conversation,
                allow_incremental_function_outputs=True,
            ):
                previous_response_id = explicit_previous_response_id
            elif self._can_use_previous_response_id(
                messages,
                previous_response_id=config_previous_response_id,
                require_config_opt_in=True,
                store=effective_store,
                conversation=effective_conversation,
            ):
                previous_response_id = config_previous_response_id

        if previous_response_id:
            request_kwargs["previous_response_id"] = previous_response_id
        else:
            request_kwargs.pop("previous_response_id", None)

        uses_incremental_input = False
        if messages is not None and "input" not in request_kwargs:
            normalize_to_jpeg = self._force_responses_input_image_jpeg()
            if previous_response_id:
                input_messages = self._build_incremental_responses_input_messages(messages)
                request_kwargs["input"] = self.formatter.format_messages_for_responses_api(
                    input_messages,
                    normalize_input_images_to_jpeg=normalize_to_jpeg,
                )
                uses_incremental_input = True
            else:
                request_kwargs["input"] = self.formatter.format_messages_for_responses_api(
                    messages,
                    normalize_input_images_to_jpeg=normalize_to_jpeg,
                )

        return _ResponsesRequestPlan(
            request_kwargs=request_kwargs,
            previous_response_id=previous_response_id,
            uses_incremental_input=uses_incremental_input,
        )

    def _prepare_responses_kwargs(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> dict[str, Any]:
        """Convert chat-style kwargs into Responses API kwargs."""
        request_plan = self._build_responses_request_plan(
            kwargs,
            allow_previous_response_id=allow_previous_response_id,
        )
        responses_kwargs = request_plan.request_kwargs
        enforce_media_wire_contract(self, responses_kwargs)
        self._apply_context_management_beta_header(responses_kwargs)
        self._apply_multi_agent_request_contract(responses_kwargs)
        self._strip_prompt_cache_breakpoints_for_unsupported_models(responses_kwargs)
        is_stream_request = bool(responses_kwargs.get("stream"))
        if request_plan.previous_response_id:
            logger.info(
                "[OpenAI] ✅ Using previous_response_id for context continuity: %s...",
                request_plan.previous_response_id[:20],
            )
            if request_plan.uses_incremental_input:
                logger.info(
                    "[OpenAI] With previous_response_id, sending %d incremental input items",
                    len(responses_kwargs.get("input") or []),
                )

        self._reject_background_stream_long_completion_window(responses_kwargs, is_stream_request)

        # Responses API does not accept the chat-completions stream flag in non-stream calls.
        responses_kwargs.pop("stream", None)

        # Token budget: Responses API expects max_output_tokens.
        if "max_output_tokens" not in responses_kwargs:
            if "max_completion_tokens" in responses_kwargs:
                responses_kwargs["max_output_tokens"] = responses_kwargs.pop("max_completion_tokens")
            elif "max_tokens" in responses_kwargs:
                responses_kwargs["max_output_tokens"] = responses_kwargs.pop("max_tokens")

        # ✅ Parallel Tool Calls (Responses API)
        if self.config.get("disable_parallel_tool_use"):
            # Responses API may support this parameter (or it might be model dependent).
            # It's safer to include it if explicitly disabled.
            responses_kwargs["parallel_tool_calls"] = False
            logger.debug("[OpenAI] Disabled parallel_tool_calls for Responses API")

        self._normalize_responses_tooling_request_kwargs(responses_kwargs)
        self._apply_computer_tool_request_defaults(responses_kwargs)
        self._normalize_compact_threshold_wire_shape(responses_kwargs)
        self._apply_persistent_reasoning_request_contract(
            responses_kwargs, suppress_tools=kwargs.get("_suppress_media_tools") is True,
        )
        # Persistent reasoning auto-enables background, so the stream completion
        # window guard must also run after that contract (background_options may
        # already have been hoisted into extra_body by the tooling normalizer).
        self._reject_background_stream_long_completion_window(responses_kwargs, is_stream_request)

        return responses_kwargs

    @staticmethod
    def _reject_background_stream_long_completion_window(
        responses_kwargs: dict[str, Any],
        is_stream_request: bool,
    ) -> None:
        if responses_kwargs.get("background") is not True or not is_stream_request:
            return
        background_options = responses_kwargs.get("background_options")
        if not isinstance(background_options, dict):
            extra_body = responses_kwargs.get("extra_body")
            background_options = extra_body.get("background_options") if isinstance(extra_body, dict) else None
        completion_window = (
            background_options.get("completion_window")
            if isinstance(background_options, dict)
            else None
        )
        if isinstance(completion_window, str) and completion_window.strip().lower() in {"2h", "8h"}:
            raise ValueError(
                "OpenAI Responses background streaming supports only the default 'soonest' "
                "completion window. For 2h/8h windows omit stream or set stream=false."
            )

    def _apply_persistent_reasoning_request_contract(
        self, responses_kwargs: dict[str, Any], *, suppress_tools: bool = False,
    ) -> None:
        """Apply the persistent reasoning (beta) wire contract to a Responses request.

        * hosted ``clock`` tool is always present;
        * documented forbidden combinations fail closed;
        * a renewal ``configuration_update`` input item is appended after the
          tool result when the previous cutoff has expired or renewal is requested.
        """
        if not request_uses_persistent_reasoning(responses_kwargs):
            responses_kwargs.pop("_persistent_previous_deadline", None)
            return

        extra_body = responses_kwargs.get("extra_body")
        if isinstance(extra_body, dict) and "tools" in extra_body:
            normalized_extra_body = dict(extra_body)
            normalized_extra_body["tools"] = ensure_clock_tool(extra_body.get("tools"))
            responses_kwargs["extra_body"] = normalized_extra_body
        else:
            responses_kwargs["tools"] = ensure_clock_tool(responses_kwargs.get("tools"))

        validate_persistent_reasoning_request(responses_kwargs, model_name=self.model)
        # A persistent turn may run the full 24h deadline; a synchronous HTTP
        # call cannot survive the SDK's 600s read timeout. Background is the
        # documented mode for long-running work, so enable it unless the
        # operator explicitly set background=false.
        if "background" not in responses_kwargs:
            responses_kwargs["background"] = True
        self._append_persistent_deadline_configuration_update(responses_kwargs)

    @staticmethod
    def _message_metadata(message: Any) -> Any:
        if isinstance(message, dict):
            return message.get("metadata")
        return getattr(message, "metadata", None)

    def _resolve_previous_persistent_deadline(self, messages: Any) -> str | None:
        """Recover the latest persisted reasoning deadline from prior turns."""
        if not isinstance(messages, list) or not messages:
            return None
        return resolve_previous_deadline_from_messages(
            messages,
            get_metadata=self._message_metadata,
        )

    def _append_persistent_deadline_configuration_update(self, responses_kwargs: dict[str, Any]) -> None:
        # Always consume the internal key first: it must never reach the SDK call.
        deadline_value = responses_kwargs.pop("_persistent_previous_deadline", None)

        input_items = responses_kwargs.get("input")
        if not isinstance(input_items, list) or not input_items:
            return

        settings = resolve_persistent_reasoning_settings(self.config)
        renew_requested = bool(settings.get("renew_deadline"))
        if not renew_requested and not deadline_requires_renewal(deadline_value):
            return

        updated_input = append_configuration_update_after_tool_output(
            input_items,
            settings.get("deadline") or PERSISTENT_REASONING_DEADLINE,
        )
        if updated_input is None:
            return
        responses_kwargs["input"] = updated_input
        logger.info(
            "[OpenAI Persistent] Appended configuration_update after tool result "
            "(renew_requested=%s expired=%s)",
            renew_requested,
            deadline_requires_renewal(deadline_value),
        )

    def _normalize_compact_threshold_wire_shape(self, responses_kwargs: dict[str, Any]) -> None:
        """Move `compact_threshold` off the SDK call surface and onto the wire.

        The OpenAI Python SDK's `responses.create()` has no top-level
        `compact_threshold` parameter, so leaving it in the call kwargs raises
        `TypeError: got an unexpected keyword argument 'compact_threshold'` and the
        request never leaves the process. The field is still a real wire field, so
        it must be carried, not dropped.

        The documented shape groups the threshold inside the compaction entry:
        `context_management: [{"type": "compaction", "compact_threshold": N}]`.
        When the operator already configured a compaction entry, fold the value in
        there. Otherwise pass it through verbatim via `extra_body` rather than
        inventing a `context_management` entry, because synthesizing one would
        silently enable server-side compaction the operator never asked for.
        """

        if "compact_threshold" not in responses_kwargs:
            return

        compact_threshold = responses_kwargs.pop("compact_threshold")
        if compact_threshold is None or isinstance(compact_threshold, bool):
            return

        context_management = responses_kwargs.get("context_management")
        if isinstance(context_management, list):
            entries = clone_json_value(context_management)
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("type") != "compaction":
                    continue
                # An explicit per-entry threshold is more specific than the
                # request-level default, so it keeps ownership.
                entry.setdefault("compact_threshold", compact_threshold)
                responses_kwargs["context_management"] = entries
                return

        self._merge_responses_extra_body(
            responses_kwargs,
            {"compact_threshold": compact_threshold},
        )

    def _prepare_input_token_count_kwargs(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> dict[str, Any]:
        request_plan = self._build_responses_request_plan(
            kwargs,
            allow_previous_response_id=allow_previous_response_id,
        )
        count_kwargs = request_plan.request_kwargs
        enforce_media_wire_contract(self, count_kwargs, counting=True)
        if request_plan.previous_response_id and request_plan.uses_incremental_input:
            logger.info(
                "[OpenAI] Token-count with previous_response_id uses %d incremental input items.",
                len(count_kwargs.get("input") or []),
            )

        self._normalize_responses_tooling_request_kwargs(count_kwargs)
        self._apply_computer_tool_request_defaults(count_kwargs)

        for key in _OPENAI_INPUT_TOKEN_COUNT_UNSUPPORTED_KEYS:
            count_kwargs.pop(key, None)

        model_name = count_kwargs.get("model")
        if not isinstance(model_name, str) or not model_name.strip():
            count_kwargs["model"] = self.model

        # Consume private turn context before the SDK allowlist discards it;
        # never normalize a provider-owned namespace as an ordinary function.
        if request_uses_persistent_reasoning(count_kwargs):
            self._apply_persistent_reasoning_request_contract(
                count_kwargs, suppress_tools=kwargs.get("_suppress_media_tools") is True,
            )
        filtered_kwargs: dict[str, Any] = {}
        for key, value in count_kwargs.items():
            if key not in _OPENAI_INPUT_TOKEN_COUNT_SUPPORTED_KEYS or value is None:
                continue
            filtered_kwargs[key] = value

        if not request_uses_persistent_reasoning(kwargs):
            self._normalize_responses_tooling_request_kwargs(filtered_kwargs)

        return filtered_kwargs

    def _normalize_input_token_count_response(self, response: Any) -> dict[str, Any]:
        input_tokens = self._get_attr_or_item(response, "input_tokens")
        if not isinstance(input_tokens, int) or isinstance(input_tokens, bool):
            input_tokens = 0

        object_type = self._get_attr_or_item(response, "object")
        if not isinstance(object_type, str) or not object_type.strip():
            object_type = "response.input_tokens"

        return {
            "object": object_type,
            "input_tokens": input_tokens,
        }

    @staticmethod
    def _build_invalid_tool_arguments_payload(
        raw_arguments: str,
        *,
        error: str,
        reason: str = "invalid_json",
    ) -> dict[str, Any]:
        return {
            "reason": reason,
            "raw": raw_arguments,
            "wrapped": {"INVALID_JSON": raw_arguments},
            "error": error,
        }

    def _parse_tool_arguments_with_metadata(
        self,
        raw_arguments: Any,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Safely parse provider-emitted tool arguments without semantic rewrites."""
        if isinstance(raw_arguments, dict):
            return dict(raw_arguments), None
        if not raw_arguments:
            return {}, None
        if isinstance(raw_arguments, str):
            try:
                parsed = json.loads(raw_arguments)
            except json.JSONDecodeError as exc:
                logger.warning("[OpenAI] Failed to parse tool arguments as JSON: %s", raw_arguments)
                return {}, self._build_invalid_tool_arguments_payload(raw_arguments, error=str(exc))
            if isinstance(parsed, dict):
                return parsed, None
            return {}, self._build_invalid_tool_arguments_payload(
                raw_arguments,
                reason="invalid_shape",
                error=f"Tool arguments must decode to a JSON object; got {type(parsed).__name__}.",
            )
        return {}, self._build_invalid_tool_arguments_payload(
            str(raw_arguments),
            reason="invalid_shape",
            error=f"Tool arguments must be a JSON object or JSON string; got {type(raw_arguments).__name__}.",
        )

    def _parse_tool_arguments(self, raw_arguments: Any) -> dict[str, Any]:
        parsed_arguments, _ = self._parse_tool_arguments_with_metadata(raw_arguments)
        return parsed_arguments

    def _parse_jsonish_payload(self, raw_payload: Any) -> Any:
        if not isinstance(raw_payload, str):
            return raw_payload
        try:
            return json.loads(raw_payload)
        except json.JSONDecodeError:
            return raw_payload

    def _normalize_shell_action(self, action: Any) -> dict[str, Any]:
        if not action:
            return {}
        return {
            key: value
            for key in (
                "commands",
                "max_output_length",
                "timeout_ms",
            )
            if (value := self._get_attr_or_item(action, key)) is not None
        }

    def _normalize_shell_output(self, raw_output: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_output, list):
            return []

        normalized_output: list[dict[str, Any]] = []
        for entry in raw_output:
            outcome = self._get_attr_or_item(entry, "outcome")
            normalized_entry = {
                key: value
                for key in ("stdout", "stderr", "created_by")
                if (value := self._get_attr_or_item(entry, key)) is not None
            }
            normalized_outcome = self._parse_jsonish_payload(outcome)
            if normalized_outcome is not None:
                normalized_entry["outcome"] = normalized_outcome
            if normalized_entry:
                normalized_output.append(normalized_entry)
        return normalized_output

    @staticmethod
    def _guess_image_generation_mime_type(raw_value: Any) -> str:
        if not isinstance(raw_value, str):
            return "image/png"
        value = raw_value.strip()
        if value.startswith("data:image/"):
            media_type = value.split(";", 1)[0].split(":", 1)[-1]
            if media_type:
                return media_type
        if value.startswith("/9j/"):
            return "image/jpeg"
        if value.startswith("UklGR"):
            return "image/webp"
        return "image/png"

    def _normalize_image_generation_result(self, raw_result: Any) -> Any:
        if hasattr(raw_result, "model_dump"):
            raw_result = _safe_openai_model_dump(raw_result)

        if isinstance(raw_result, str):
            normalized = raw_result.strip()
            return normalized or None

        if isinstance(raw_result, (dict, list)):
            candidate = clone_json_value(raw_result)
            return candidate if candidate else None

        return raw_result if raw_result is not None else None

    def _normalize_image_generation_images(self, raw_images: Any) -> list[Any]:
        if not isinstance(raw_images, list):
            return []

        normalized_images: list[Any] = []
        for raw_image in raw_images:
            if hasattr(raw_image, "model_dump"):
                candidate = _safe_openai_model_dump(raw_image)
            elif isinstance(raw_image, (dict, list)):
                candidate = clone_json_value(raw_image)
            elif isinstance(raw_image, str):
                candidate = raw_image.strip()
            else:
                continue

            if candidate:
                normalized_images.append(candidate)

        return normalized_images

    def _image_generation_payload_to_markdown(self, raw_payload: Any) -> str | None:
        payload = self._normalize_image_generation_result(raw_payload)
        if payload is None:
            return None

        if isinstance(payload, str):
            if payload.startswith(("http://", "https://", "data:image/")):
                return build_image_markdown(payload)
            mime_type = self._guess_image_generation_mime_type(payload)
            return build_image_markdown(f"data:{mime_type};base64,{payload}")

        if not isinstance(payload, dict):
            return None

        image_url = payload.get("url")
        if isinstance(image_url, str) and image_url.strip():
            return build_image_markdown(image_url.strip())

        image_url_payload = payload.get("image_url")
        if isinstance(image_url_payload, dict):
            nested_url = image_url_payload.get("url")
            if isinstance(nested_url, str) and nested_url.strip():
                return build_image_markdown(nested_url.strip())
        elif isinstance(image_url_payload, str) and image_url_payload.strip():
            return build_image_markdown(image_url_payload.strip())

        b64_data = payload.get("b64_json") or payload.get("data") or payload.get("image") or payload.get("result")
        if isinstance(b64_data, str) and b64_data.strip():
            normalized_b64 = b64_data.strip()
            mime_type = self._guess_image_generation_mime_type(normalized_b64)
            return build_image_markdown(f"data:{mime_type};base64,{normalized_b64}")

        return None

    def _append_image_generation_content_parts(self, item: Any, content_parts: list[str]) -> bool:
        payloads: list[Any] = []

        result = self._normalize_image_generation_result(self._get_attr_or_item(item, "result"))
        if result is not None:
            payloads.append(result)

        payloads.extend(
            self._normalize_image_generation_images(
                self._get_attr_or_item(item, "generated_images") or self._get_attr_or_item(item, "images")
            )
        )

        image_found = False
        for payload in payloads:
            markdown = self._image_generation_payload_to_markdown(payload)
            if not markdown:
                continue
            content_parts.append(markdown)
            image_found = True

        return image_found

    @staticmethod
    def _normalize_string_sequence(raw_values: Any) -> list[str]:
        if not isinstance(raw_values, list):
            return []

        normalized: list[str] = []
        for raw_value in raw_values:
            if isinstance(raw_value, str) and raw_value.strip():
                normalized.append(raw_value.strip())
        return normalized

    def _normalize_file_search_results(self, raw_results: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_results, list):
            return []

        normalized_results: list[dict[str, Any]] = []
        for raw_result in raw_results:
            normalized_result: dict[str, Any] = {}
            for key in ("file_id", "filename", "text"):
                value = self._get_attr_or_item(raw_result, key)
                if isinstance(value, str) and value.strip():
                    normalized_result[key] = value.strip()

            score = self._get_attr_or_item(raw_result, "score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                normalized_result["score"] = float(score)

            attributes = self._get_attr_or_item(raw_result, "attributes")
            if isinstance(attributes, dict) and attributes:
                normalized_result["attributes"] = attributes

            if normalized_result:
                normalized_results.append(normalized_result)

        return normalized_results

    def _normalize_tool_search_loaded_tools(self, raw_tools: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_tools, list):
            return []

        normalized_tools: list[dict[str, Any]] = []
        for raw_tool in raw_tools:
            if hasattr(raw_tool, "model_dump"):
                candidate = _safe_openai_model_dump(raw_tool)
            elif isinstance(raw_tool, dict):
                candidate = clone_json_value(raw_tool)
            else:
                continue
            if isinstance(candidate, dict) and candidate:
                normalized_tools.append(candidate)

        return normalized_tools

    def _build_tool_search_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type not in {"tool_search_call", "tool_search_output"}:
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if item_type == "tool_search_output":
            output_type = "native_tool_result"
        elif status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status or ("completed" if item_type == "tool_search_output" else None),
            "item_id": self._get_attr_or_item(item, "id"),
            "item_type": item_type,
            "execution": self._get_attr_or_item(item, "execution"),
            "call_id": self._get_attr_or_item(item, "call_id"),
        }

        arguments = self._get_attr_or_item(item, "arguments")
        normalized_arguments = self._parse_jsonish_payload(arguments)
        if normalized_arguments is not None:
            data["arguments"] = normalized_arguments

        query = self._get_attr_or_item(item, "query")
        if isinstance(query, str) and query.strip():
            data["query"] = query.strip()

        tools = self._normalize_tool_search_loaded_tools(self._get_attr_or_item(item, "tools"))
        if tools:
            data["tools"] = tools
            data["tool_count"] = len(tools)

        return {
            "type": output_type,
            "tool_name": "tool_search",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _normalize_apply_patch_operation(self, raw_operation: Any) -> dict[str, Any] | None:
        if hasattr(raw_operation, "model_dump"):
            candidate = _safe_openai_model_dump(raw_operation)
        elif isinstance(raw_operation, dict):
            candidate = clone_json_value(raw_operation)
        else:
            return None

        return candidate if isinstance(candidate, dict) and candidate else None

    def _build_apply_patch_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "apply_patch_call":
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status,
            "item_id": self._get_attr_or_item(item, "id"),
            "call_id": self._get_attr_or_item(item, "call_id"),
        }
        operation = self._normalize_apply_patch_operation(self._get_attr_or_item(item, "operation"))
        if operation:
            data["operation"] = operation

        return {
            "type": output_type,
            "tool_name": "apply_patch",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _build_multi_agent_replay_content_part(self, item: Any) -> dict[str, Any] | None:
        """hosted Multi-agent item을 durable replay 파트로 승격한다.

        multi_agent_call / multi_agent_call_output / agent_message는 애플리케이션이
        실행하지 않는 hosted 항목이지만, 공식 문서는 store=false replay에서
        모든 output item을 순서대로 되돌려 보내라고 요구한다. 저장 형태를
        Responses 입력 계약(`_normalize_multi_agent_item_input`)과 동일하게 두어
        새 변환 없이 그대로 되돌아가게 한다. id가 없는 항목은 replay가
        불가능하므로 지어내지 않고 버린다.
        """
        item_type = self._get_attr_or_item(item, "type")
        if item_type not in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
            return None
        item_id = self._get_attr_or_item(item, "id")
        if not isinstance(item_id, str) or not item_id.strip():
            logger.warning(
                "[OpenAI] Dropping Multi-agent %s item without id; it cannot be replayed",
                item_type,
            )
            return None

        part: dict[str, Any] = {"type": item_type, "id": item_id.strip()}
        for key in ("call_id", "action", "arguments", "status"):
            value = self._get_attr_or_item(item, key)
            if isinstance(value, str) and value.strip():
                part[key] = value if key == "arguments" else value.strip()
        for key in ("output", "content", "agent"):
            value = self._get_attr_or_item(item, key)
            if value is None:
                continue
            normalized = to_json_compatible(value)
            if normalized is not None:
                part[key] = normalized
        for key in ("author", "recipient"):
            value = self._get_attr_or_item(item, key)
            if isinstance(value, str) and value.strip():
                part[key] = value.strip()
        return part

    def _build_multi_agent_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        """GPT-5.6 Multi-agent(beta) item 번역.

        multi_agent_call / multi_agent_call_output은 hosted 액션이므로
        애플리케이션이 실행하거나 output을 제출하면 안 된다. 여기서는 tracing용
        native tool event로만 투영한다. 로컬 SDK에 typed 모델이 없어 raw
        payload passthrough를 사용한다.
        """
        item_type = self._get_attr_or_item(item, "type")
        if item_type not in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if item_type == "multi_agent_call_output":
            output_type = "native_tool_result"
        elif status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status,
            "item_id": self._get_attr_or_item(item, "id"),
            "item_type": item_type,
            "call_id": self._get_attr_or_item(item, "call_id"),
        }

        action = self._get_attr_or_item(item, "action")
        if isinstance(action, str) and action.strip():
            data["action"] = action.strip()

        arguments = self._parse_jsonish_payload(self._get_attr_or_item(item, "arguments"))
        if arguments is not None:
            data["arguments"] = arguments

        output_payload = self._get_attr_or_item(item, "output")
        if output_payload is not None:
            normalized_output = to_json_compatible(output_payload)
            if normalized_output is not None:
                data["output"] = normalized_output

        agent_name = self._resolve_item_agent_name(item)
        if agent_name:
            data["agent_name"] = agent_name

        for participant_key in ("author", "recipient"):
            participant = self._get_attr_or_item(item, participant_key)
            if isinstance(participant, str) and participant.strip():
                data[participant_key] = participant.strip()

        if item_type == "agent_message":
            content = self._get_attr_or_item(item, "content")
            if content is not None:
                normalized_content = to_json_compatible(content)
                if normalized_content is not None:
                    data["content"] = normalized_content

        return {
            "type": output_type,
            "tool_name": "multi_agent",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _build_programmatic_tool_calling_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        """GPT-5.6 Programmatic Tool Calling program/program_output item 번역.

        로컬 SDK에는 아직 typed program item 모델이 없어서 apply_patch/tool_search와
        같은 permissive raw payload passthrough를 사용한다.
        """
        item_type = self._get_attr_or_item(item, "type")
        if item_type not in {"program", "program_output"}:
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if item_type == "program_output":
            output_type = "native_tool_result"
        elif status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status or ("completed" if item_type == "program_output" else None),
            "item_id": self._get_attr_or_item(item, "id"),
            "item_type": item_type,
            "call_id": self._get_attr_or_item(item, "call_id"),
        }

        # program item: 생성된 JavaScript와 resume/replay용 opaque fingerprint.
        code = self._get_attr_or_item(item, "code")
        if isinstance(code, str) and code.strip():
            data["code"] = code

        fingerprint = self._get_attr_or_item(item, "fingerprint")
        if isinstance(fingerprint, str) and fingerprint.strip():
            data["fingerprint"] = fingerprint.strip()

        # program_output item: 최종 결과는 result(JSON string) 필드다.
        result_payload = self._parse_jsonish_payload(self._get_attr_or_item(item, "result"))
        if result_payload is None:
            result_payload = self._parse_jsonish_payload(self._get_attr_or_item(item, "output"))
        if result_payload is not None:
            data["result"] = result_payload

        return {
            "type": output_type,
            "tool_name": "programmatic_tool_calling",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _build_image_generation_native_tool_event(
        self,
        item: Any,
        *,
        phase: str | None = None,
    ) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "image_generation_call":
            return None

        raw_status = self._get_attr_or_item(item, "status")
        status = raw_status
        output_type = "native_tool_update"

        if phase == "added":
            output_type = "native_tool_call"
            status = status or "calling"
        elif phase == "done":
            output_type = "native_tool_result"
            status = status or "completed"
        elif raw_status == "in_progress":
            output_type = "native_tool_call"
        elif raw_status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        item_id = self._get_attr_or_item(item, "id")
        data: dict[str, Any] = {
            "status": status,
            "item_id": item_id,
        }
        if isinstance(item_id, str) and item_id.strip():
            # Native tool chunks use tool_id as their stable call/result identity.
            # Without this, streaming falls back to per-step synthetic ids and can
            # persist assistant tool_calls that never match the later result row.
            data["tool_id"] = item_id.strip()

        revised_prompt = self._get_attr_or_item(item, "revised_prompt")
        if isinstance(revised_prompt, str) and revised_prompt.strip():
            data["revised_prompt"] = revised_prompt.strip()

        action = self._get_attr_or_item(item, "action")
        if isinstance(action, str) and action.strip():
            data["action"] = action.strip()

        result = self._normalize_image_generation_result(self._get_attr_or_item(item, "result"))
        if result is not None:
            data["result"] = result

        images = self._normalize_image_generation_images(
            self._get_attr_or_item(item, "generated_images") or self._get_attr_or_item(item, "images")
        )
        if images:
            data["images"] = images
            data["image_count"] = len(images)

        return {
            "type": output_type,
            "tool_name": "image_generation",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _normalize_web_search_source(self, raw_source: Any) -> dict[str, Any] | None:
        if hasattr(raw_source, "model_dump"):
            candidate = _safe_openai_model_dump(raw_source)
        elif isinstance(raw_source, dict):
            candidate = clone_json_value(raw_source)
        else:
            candidate = {
                key: value
                for key in ("url", "title", "source", "type")
                if (value := self._get_attr_or_item(raw_source, key)) is not None
            }

        if not isinstance(candidate, dict) or not candidate:
            return None

        url = candidate.get("url") or candidate.get("uri")
        if isinstance(url, str):
            url = url.strip()
        else:
            url = ""
        if not url:
            return None

        normalized: dict[str, Any] = {"url": url}
        title = candidate.get("title")
        if isinstance(title, str) and title.strip():
            normalized["title"] = title.strip()

        for key in ("type", "source", "index"):
            value = candidate.get(key)
            if value not in (None, ""):
                normalized[key] = value

        return normalized

    def _normalize_web_search_sources(self, raw_sources: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_sources, list):
            return []

        normalized_sources: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for raw_source in raw_sources:
            normalized = self._normalize_web_search_source(raw_source)
            if not normalized:
                continue
            url = str(normalized.get("url") or "")
            if url in seen_urls:
                continue
            seen_urls.add(url)
            normalized_sources.append(normalized)
        return normalized_sources

    def _normalize_web_search_action(self, raw_action: Any) -> dict[str, Any] | None:
        if hasattr(raw_action, "model_dump"):
            candidate = _safe_openai_model_dump(raw_action)
        elif isinstance(raw_action, dict):
            candidate = clone_json_value(raw_action)
        else:
            candidate = {
                key: value
                for key in ("type", "queries", "query", "sources")
                if (value := self._get_attr_or_item(raw_action, key)) is not None
            }

        if not isinstance(candidate, dict) or not candidate:
            return None

        normalized: dict[str, Any] = {
            key: value
            for key, value in candidate.items()
            if key not in {"type", "queries", "query", "sources"} and value not in (None, "")
        }

        action_type = candidate.get("type")
        if isinstance(action_type, str) and action_type.strip():
            normalized["type"] = action_type.strip()

        queries = self._normalize_string_sequence(candidate.get("queries"))
        query = candidate.get("query")
        if isinstance(query, str) and query.strip():
            stripped_query = query.strip()
            normalized["query"] = stripped_query
            if stripped_query not in queries:
                queries.append(stripped_query)
        if queries:
            normalized["queries"] = queries

        sources = self._normalize_web_search_sources(candidate.get("sources"))
        if sources:
            normalized["sources"] = sources

        return normalized or None

    def _build_web_search_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "web_search_call":
            return None

        status = self._get_attr_or_item(item, "status")
        normalized_status = str(status or "").strip().lower()
        output_type = "native_tool_update"
        # Final Responses payloads and response.output_item.done events may omit
        # web_search_call.status even though the item is already terminal.  Treat
        # missing status as completed at this owner; streaming added events
        # explicitly override the projection back to an in-progress call.
        if normalized_status in {"in_progress", "searching"}:
            output_type = "native_tool_call"
        elif not normalized_status or normalized_status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status or "completed",
            "item_id": self._get_attr_or_item(item, "id"),
        }

        action = self._normalize_web_search_action(self._get_attr_or_item(item, "action"))
        if action:
            data["action"] = action
            if action.get("queries"):
                data["queries"] = action["queries"]
            if action.get("sources"):
                data["sources"] = action["sources"]
                data["source_count"] = len(action["sources"])

        queries = self._normalize_string_sequence(self._get_attr_or_item(item, "queries"))
        if queries:
            existing_queries = data.get("queries") if isinstance(data.get("queries"), list) else []
            data["queries"] = [*existing_queries, *[query for query in queries if query not in existing_queries]]

        sources = self._normalize_web_search_sources(
            self._get_attr_or_item(item, "sources") or self._get_attr_or_item(item, "results")
        )
        if sources:
            existing_sources = data.get("sources") if isinstance(data.get("sources"), list) else []
            seen_urls = {str(source.get("url") or "") for source in existing_sources if isinstance(source, dict)}
            data["sources"] = [
                *existing_sources,
                *[source for source in sources if str(source.get("url") or "") not in seen_urls],
            ]
            data["source_count"] = len(data["sources"])

        provider_name = self._native_provider_name()
        return {
            "type": output_type,
            "tool_name": "web_search",
            "provider": provider_name,
            "native_tool_provider": provider_name,
            "provider_native_tool_name": "web_search_call",
            "attribution_provider": "unknown",
            "usage_observability": "opaque",
            "data": data,
        }

    def _build_video_read_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        """GPT-6.3 Astra ``video_read_call`` item 번역.

        ``video_read``는 hosted 도구이므로 서버가 실행하고, 이 아이템은 그 읽기의
        영수증이다. 별도 video read 요금은 없고 모델이 처리한 프레임·오디오가 입력
        토큰으로 청구되므로, 읽은 구간을 남겨야 어떤 구간이 비용을 만들었는지 사후에
        설명할 수 있다. 같은 구간을 두 번 읽으면 두 번 청구되므로 이 활동은
        retry-unsafe 진행으로도 기록되어야 한다.
        """
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "video_read_call":
            return None

        status = self._get_attr_or_item(item, "status")
        normalized_status = str(status or "").strip().lower()
        output_type = "native_tool_update"
        if normalized_status in {"in_progress", "reading"}:
            output_type = "native_tool_call"
        elif not normalized_status or normalized_status in {"completed", "failed", "incomplete"}:
            # 종료 payload는 status를 생략할 수 있다. 이 owner에서는 이미 terminal로 본다.
            output_type = "native_tool_result"

        data: dict[str, Any] = {
            "status": status or "completed",
            "item_id": self._get_attr_or_item(item, "id"),
            "call_id": self._get_attr_or_item(item, "call_id"),
            "execution": self._get_attr_or_item(item, "execution"),
            "video_id": self._get_attr_or_item(item, "video_id"),
        }

        for key in ("start_seconds", "end_seconds", "compression"):
            value = self._get_attr_or_item(item, key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                data[key] = value

        modalities = self._normalize_string_sequence(self._get_attr_or_item(item, "modalities"))
        if modalities:
            data["modalities"] = modalities

        frames = self._get_attr_or_item(item, "frames")
        if frames is not None:
            fps = self._get_attr_or_item(frames, "fps")
            size = self._get_attr_or_item(frames, "size")
            frame_projection: dict[str, Any] = {}
            if isinstance(fps, (int, float)) and not isinstance(fps, bool):
                frame_projection["fps"] = fps
            if size is not None:
                dimension = {
                    key: value
                    for key, value in (
                        ("width", self._get_attr_or_item(size, "width")),
                        ("height", self._get_attr_or_item(size, "height")),
                    )
                    if isinstance(value, int) and not isinstance(value, bool)
                }
                if dimension:
                    frame_projection["size"] = dimension
            if frame_projection:
                data["frames"] = frame_projection

        provider_name = self._native_provider_name()
        return {
            "type": output_type,
            "tool_name": "video_read",
            "provider": provider_name,
            "native_tool_provider": provider_name,
            "provider_native_tool_name": "video_read_call",
            "usage_observability": "provider_usage",
            "data": data,
        }

    def _build_file_search_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type not in {"file_search_call", "attachment_search_call"}:
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete"}:
            output_type = "native_tool_result"

        return {
            "type": output_type,
            "tool_name": "file_search",
            "provider": self._native_provider_name(),
            "data": {
                "status": status,
                "item_id": self._get_attr_or_item(item, "id"),
                "queries": self._normalize_string_sequence(self._get_attr_or_item(item, "queries")),
                "results": self._normalize_file_search_results(self._get_attr_or_item(item, "results")),
            },
        }

    def _normalize_computer_action(self, raw_action: Any) -> dict[str, Any] | None:
        if raw_action is None:
            return None

        if hasattr(raw_action, "model_dump"):
            candidate = _safe_openai_model_dump(raw_action)
        elif isinstance(raw_action, dict):
            candidate = dict(raw_action)
        else:
            candidate = {
                key: value
                for key in (
                    "type",
                    "x",
                    "y",
                    "button",
                    "path",
                    "keys",
                    "text",
                    "scroll_x",
                    "scroll_y",
                )
                if (value := self._get_attr_or_item(raw_action, key)) is not None
            }

        action_type = candidate.get("type")
        if not isinstance(action_type, str) or not action_type.strip():
            return None
        candidate["type"] = action_type.strip()
        return candidate

    def _normalize_computer_actions(self, raw_actions: Any) -> list[dict[str, Any]]:
        if isinstance(raw_actions, list):
            normalized_actions: list[dict[str, Any]] = []
            for raw_action in raw_actions:
                normalized_action = self._normalize_computer_action(raw_action)
                if normalized_action:
                    normalized_actions.append(normalized_action)
            return normalized_actions

        normalized_action = self._normalize_computer_action(raw_actions)
        return [normalized_action] if normalized_action else []

    def _normalize_computer_pending_safety_checks(self, raw_checks: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_checks, list):
            return []

        normalized_checks: list[dict[str, Any]] = []
        for raw_check in raw_checks:
            check_id = self._get_attr_or_item(raw_check, "id")
            if not isinstance(check_id, str) or not check_id.strip():
                continue

            normalized_check: dict[str, Any] = {"id": check_id.strip()}
            for key in ("code", "message"):
                value = self._get_attr_or_item(raw_check, key)
                if isinstance(value, str) and value.strip():
                    normalized_check[key] = value.strip()
            normalized_checks.append(normalized_check)
        return normalized_checks

    def _build_computer_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "computer_call":
            return None

        item_id = self._get_attr_or_item(item, "id")
        call_id = self._get_attr_or_item(item, "call_id")
        tool_id = call_id or item_id

        actions = self._normalize_computer_actions(self._get_attr_or_item(item, "actions"))
        if not actions:
            actions = self._normalize_computer_actions(self._get_attr_or_item(item, "action"))

        data: dict[str, Any] = {
            "status": self._get_attr_or_item(item, "status"),
            "item_id": item_id,
            "tool_id": tool_id,
            "call_id": call_id,
            "pending_safety_checks": self._normalize_computer_pending_safety_checks(
                self._get_attr_or_item(item, "pending_safety_checks")
            ),
        }
        if actions:
            data["actions"] = actions
            if len(actions) == 1:
                data["action"] = actions[0]

        return {
            "type": "native_tool_call",
            "tool_name": "computer_use",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _build_mcp_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        server_label = self._get_attr_or_item(item, "server_label")
        if item_type == "mcp_list_tools":
            return {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": self._native_provider_name(),
                "data": {
                    "status": "listed_tools",
                    "server_label": server_label,
                    "item_id": self._get_attr_or_item(item, "id"),
                    "tools": self._get_attr_or_item(item, "tools", []) or [],
                },
            }

        if item_type == "mcp_call":
            error_payload = self._get_attr_or_item(item, "error")
            return {
                "type": "native_tool_result",
                "tool_name": "mcp",
                "provider": self._native_provider_name(),
                "data": {
                    "status": "failed" if error_payload else "completed",
                    "server_label": server_label,
                    "item_id": self._get_attr_or_item(item, "id"),
                    "approval_request_id": self._get_attr_or_item(item, "approval_request_id"),
                    "name": self._get_attr_or_item(item, "name"),
                    "arguments": self._parse_jsonish_payload(self._get_attr_or_item(item, "arguments")),
                    "output": self._parse_jsonish_payload(self._get_attr_or_item(item, "output")),
                    "error": error_payload,
                },
            }

        if item_type == "mcp_approval_request":
            approval_request_id = self._get_attr_or_item(item, "approval_request_id") or self._get_attr_or_item(
                item, "id"
            )
            return {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": self._native_provider_name(),
                "data": {
                    "status": "approval_requested",
                    "item_id": self._get_attr_or_item(item, "id"),
                    "server_label": server_label,
                    "approval_request_id": approval_request_id,
                    "name": self._get_attr_or_item(item, "name"),
                    "arguments": self._parse_jsonish_payload(self._get_attr_or_item(item, "arguments")),
                },
            }

        return None

    def _build_shell_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        item_id = self._get_attr_or_item(item, "id")
        call_id = self._get_attr_or_item(item, "call_id")
        tool_id = call_id or item_id

        if item_type == "shell_call":
            return {
                "type": "native_tool_call",
                "tool_name": "shell",
                "provider": self._native_provider_name(),
                "data": {
                    "status": self._get_attr_or_item(item, "status"),
                    "item_id": item_id,
                    "tool_id": tool_id,
                    "call_id": call_id,
                    "action": self._normalize_shell_action(self._get_attr_or_item(item, "action")),
                    "created_by": self._get_attr_or_item(item, "created_by"),
                },
            }

        if item_type == "shell_call_output":
            return {
                "type": "native_tool_result",
                "tool_name": "shell",
                "provider": self._native_provider_name(),
                "data": {
                    "status": self._get_attr_or_item(item, "status"),
                    "item_id": item_id,
                    "tool_id": tool_id,
                    "call_id": call_id,
                    "max_output_length": self._get_attr_or_item(item, "max_output_length"),
                    "output": self._normalize_shell_output(self._get_attr_or_item(item, "output", [])),
                    "created_by": self._get_attr_or_item(item, "created_by"),
                },
            }

        return None

    def _normalize_code_interpreter_outputs(self, raw_outputs: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_outputs, list):
            return []

        normalized_outputs: list[dict[str, Any]] = []
        for raw_output in raw_outputs:
            output_type = self._get_attr_or_item(raw_output, "type")
            if not isinstance(output_type, str) or not output_type.strip():
                continue

            normalized_output: dict[str, Any] = {"type": output_type.strip()}
            if normalized_output["type"] == "logs":
                logs = self._get_attr_or_item(raw_output, "logs")
                if isinstance(logs, str):
                    normalized_output["logs"] = logs
            elif normalized_output["type"] == "image":
                url = self._get_attr_or_item(raw_output, "url")
                if isinstance(url, str) and url.strip():
                    normalized_output["url"] = url.strip()

            if len(normalized_output) > 1:
                normalized_outputs.append(normalized_output)

        return normalized_outputs

    def _build_code_interpreter_native_tool_event(self, item: Any) -> dict[str, Any] | None:
        item_type = self._get_attr_or_item(item, "type")
        if item_type != "code_interpreter_call":
            return None

        status = self._get_attr_or_item(item, "status")
        output_type = "native_tool_update"
        if status == "in_progress":
            output_type = "native_tool_call"
        elif status in {"completed", "failed", "incomplete", "interpreting"}:
            output_type = "native_tool_result" if status in {"completed", "failed", "incomplete"} else "native_tool_update"

        data: dict[str, Any] = {
            "status": status,
            "item_id": self._get_attr_or_item(item, "id"),
            "container_id": self._get_attr_or_item(item, "container_id"),
        }

        code = self._get_attr_or_item(item, "code")
        if isinstance(code, str):
            data["code"] = code

        outputs = self._normalize_code_interpreter_outputs(self._get_attr_or_item(item, "outputs"))
        if outputs:
            data["outputs"] = outputs

        return {
            "type": output_type,
            "tool_name": "code_execution",
            "provider": self._native_provider_name(),
            "data": data,
        }

    def _normalize_output_text_annotations(self, raw_annotations: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_annotations, list):
            return []

        normalized_annotations: list[dict[str, Any]] = []
        for raw_annotation in raw_annotations:
            annotation_type = self._get_attr_or_item(raw_annotation, "type")
            if not isinstance(annotation_type, str) or not annotation_type.strip():
                continue

            normalized_annotation: dict[str, Any] = {"type": annotation_type.strip()}
            for key in (
                "file_id",
                "container_id",
                "filename",
                "url",
                "title",
                "start_index",
                "end_index",
                "index",
            ):
                value = self._get_attr_or_item(raw_annotation, key)
                if value is not None:
                    normalized_annotation[key] = value

            if len(normalized_annotation) > 1:
                normalized_annotations.append(normalized_annotation)

        return normalized_annotations

    def _normalize_response_citations(self, raw_citations: Any) -> list[str]:
        if not isinstance(raw_citations, list):
            return []

        normalized_citations: list[str] = []
        for raw_citation in raw_citations:
            if not isinstance(raw_citation, str):
                continue
            normalized_citation = raw_citation.strip()
            if normalized_citation:
                normalized_citations.append(normalized_citation)

        return normalized_citations

    def _convert_tools_for_responses_api(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert chat-completions style tool definitions to Responses API format."""
        converted = []
        for tool in tools:
            canonical_tool = self._convert_utcp_to_native(tool)
            if not isinstance(canonical_tool, dict):
                converted.append(canonical_tool)
                continue
            if canonical_tool.get("type") != "function":
                converted.append(canonical_tool)
                continue

            function_payload = canonical_tool.get("function")
            if not isinstance(function_payload, dict):
                function_payload = {}

            tool_name = self._require_openai_tool_name(
                function_payload.get("name") or canonical_tool.get("name"),
                tool_type="function",
            )
            parameters = function_payload.get("parameters")
            if not isinstance(parameters, dict):
                parameters = {"type": "object", "properties": {}}

            responses_tool = {
                "type": "function",
                "name": tool_name,
                "description": function_payload.get("description")
                or canonical_tool.get("description", ""),
                "parameters": parameters,
            }

            strict_value = function_payload.get("strict")
            if strict_value is None:
                strict_value = canonical_tool.get("strict")
            coerced_strict = coerce_bool_value(strict_value, default=None)
            responses_tool["strict"] = coerced_strict if coerced_strict is not None else False

            if isinstance(canonical_tool.get("defer_loading"), bool):
                responses_tool["defer_loading"] = canonical_tool["defer_loading"]

            converted.append(responses_tool)
        return converted

    def _parse_responses_result(
        self,
        response: Any,
        *,
        preserve_output_text_identity: bool = False,
    ) -> tuple[str | list[dict[str, Any]], list[dict[str, Any]] | None, dict[str, Any] | None]:
        """Responses API 결과를 (content, tool_calls, metadata) 튜플로 정규화"""
        if not response:
            logger.warning("[OpenAI] _parse_responses_result: response is None or empty")
            return "", None, None

        logger.debug("[OpenAI] Response type: %s", type(response))

        output_items = self._get_attr_or_item(response, "output", []) or []
        logger.info(f"[OpenAI] output_items count: {len(output_items)}")
        if output_items:
            logger.info(
                f"[OpenAI] output_items types: {[self._get_attr_or_item(item, 'type') for item in output_items]}"
            )

        content_parts: list[str | dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        seen_tool_call_ids: set[str] = set()
        native_tool_events: list[dict[str, Any]] = []
        mcp_approval_requests: list[dict[str, Any]] = []
        skipped_non_user_visible_message = False

        response_id = self._get_attr_or_item(response, "id")

        for item in output_items:
            item_type = self._get_attr_or_item(item, "type")
            logger.debug(f"[OpenAI] Processing output item type: {item_type}")

            if item_type == "message":
                if self._is_non_user_visible_responses_message_item(item):
                    logger.debug("[OpenAI] Skipping non-user-visible Responses message item (type=%s)", item_type)
                    skipped_non_user_visible_message = True
                    continue
                if self._is_subagent_attributed_item(item) and not self._is_commentary_responses_message_item(item):
                    # Multi-agent scratch/final text는 /root가 소유하지만, Responses가
                    # 명시적으로 commentary로 라벨한 intermediate message는 사용자 가시다.
                    logger.debug(
                        "[OpenAI] Skipping subagent-attributed message item (agent=%s)",
                        self._resolve_item_agent_name(item),
                    )
                    continue
                message_replay_fields = self._build_message_replay_content_fields(item)
                message_item_id = self._get_attr_or_item(item, "id")
                for content_index, segment in enumerate(self._get_attr_or_item(item, "content", [])):
                    segment_type = self._get_attr_or_item(segment, "type")
                    if segment_type == "output_text":
                        text_value = self._get_attr_or_item(segment, "text", "")
                        segment_annotations = self._normalize_output_text_annotations(
                            self._get_attr_or_item(segment, "annotations")
                        )
                        if segment_annotations or message_replay_fields or preserve_output_text_identity:
                            text_part = {
                                "type": "text",
                                "text": text_value,
                            }
                            if segment_annotations:
                                text_part["annotations"] = segment_annotations
                            if message_replay_fields:
                                text_part.update(message_replay_fields)
                            if (
                                preserve_output_text_identity
                                and isinstance(message_item_id, str)
                                and message_item_id.strip()
                            ):
                                text_part["_stream_text_part_key"] = [message_item_id.strip(), content_index]
                            content_parts.append(text_part)
                        else:
                            content_parts.append(text_value)
                    elif segment_type == "refusal":
                        content_parts.append(self._get_attr_or_item(segment, "refusal", ""))
                    elif segment_type == "output_image":
                        # 이미지 URL을 마크다운 형식으로 추가
                        image_url = self._get_attr_or_item(segment, "url")
                        if image_url:
                            content_parts.append(build_image_markdown(image_url))
                            logger.info(f"[OpenAI] Image generated: {image_url}")

            elif item_type == "function_call" or item_type == "tool_call":
                provider_tool_name = self._get_attr_or_item(item, "name", "")
                tool_id = self._get_attr_or_item(item, "call_id") or self._get_attr_or_item(item, "id")

                # ✅ Skip tool calls with missing or empty names (incomplete/malformed)
                if not provider_tool_name:
                    logger.warning(f"[OpenAI] Skipping tool_call with empty name (id={tool_id}, item={item})")
                    continue

                parsed_arguments, invalid_tool_arguments = self._parse_tool_arguments_with_metadata(
                    self._get_attr_or_item(item, "arguments")
                )
                tool_call_identity = tool_id.strip() if isinstance(tool_id, str) and tool_id.strip() else None
                if tool_call_identity and tool_call_identity in seen_tool_call_ids:
                    logger.debug("[OpenAI] Skipping duplicate Responses tool_call id=%s", tool_call_identity)
                    continue

                tool_call_payload = {
                    "id": tool_id,
                    "name": provider_tool_name,
                    "args": parsed_arguments,
                }
                if invalid_tool_arguments:
                    tool_call_payload["invalid_tool_arguments"] = invalid_tool_arguments
                # GPT-5.6 Programmatic Tool Calling: program-issued function call은
                # caller 링크를 유지해야 애플리케이션이 call_id/caller를 되돌려줄 수 있다.
                caller = self._get_attr_or_item(item, "caller")
                if isinstance(caller, str) and caller.strip():
                    tool_call_payload["caller"] = caller.strip()
                elif isinstance(caller, dict) and caller:
                    tool_call_payload["caller"] = clone_json_value(caller)
                elif caller is not None and hasattr(caller, "model_dump"):
                    normalized_caller = _safe_openai_model_dump(caller)
                    if isinstance(normalized_caller, dict) and normalized_caller:
                        tool_call_payload["caller"] = normalized_caller
                tool_calls.append(tool_call_payload)
                if tool_call_identity:
                    seen_tool_call_ids.add(tool_call_identity)
                content_parts.append(self._build_tool_use_content_part(tool_calls[-1]))

            elif item_type == "reasoning":
                thinking_part = self._build_thinking_content_part(
                    item,
                    response_id=response_id if isinstance(response_id, str) else None,
                )
                if thinking_part is not None:
                    content_parts.append(thinking_part)

            elif item_type == "compaction":
                compaction_part = self._build_compaction_content_part(item)
                if compaction_part is not None:
                    content_parts.append(compaction_part)

            elif item_type == "web_search_call":
                native_tool_event = self._build_web_search_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)
                # UI/native metadata is not model input. Preserve the public
                # Responses item in output order for stateless continuation.
                # Older compatible backends may emit display-only partial
                # events: do not invent their missing identity/action fields.
                replay_id = self._get_attr_or_item(item, "id")
                replay_status = self._get_attr_or_item(item, "status") or "completed"
                replay_action = to_json_compatible(self._get_attr_or_item(item, "action"))
                if (
                    isinstance(replay_id, str) and replay_id.strip()
                    and replay_status in {"in_progress", "searching", "completed", "failed"}
                    and isinstance(replay_action, dict)
                    and replay_action.get("type") in {"search", "open_page", "find_in_page"}
                ):
                    content_parts.append({
                        "type": "web_search_call", "id": replay_id,
                        "status": replay_status, "action": clone_json_value(replay_action),
                    })

            elif item_type in {"file_search_call", "attachment_search_call"}:
                native_tool_event = self._build_file_search_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type == "video_read_call":
                # hosted video_read의 읽기 영수증. 별도 read 요금은 없고 모델이 처리한
                # 프레임·오디오가 입력 토큰으로 청구되므로, 어느 구간을 읽었는지 남긴다.
                # replay item은 임의로 만들지 않는다: 이 아이템을 다음 요청 input에
                # 재전송하는 형태는 아직 검증되지 않았다.
                native_tool_event = self._build_video_read_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type in {"tool_search_call", "tool_search_output"}:
                native_tool_event = self._build_tool_search_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type == "apply_patch_call":
                native_tool_event = self._build_apply_patch_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type in {"program", "program_output"}:
                native_tool_event = self._build_programmatic_tool_calling_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
                native_tool_event = self._build_multi_agent_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)
                # hosted 협업 액션은 실행하지 않지만, store=false stateless
                # continuation에서는 공개 item을 output 순서대로 되돌려야 한다.
                multi_agent_replay_part = self._build_multi_agent_replay_content_part(item)
                if multi_agent_replay_part is not None:
                    content_parts.append(multi_agent_replay_part)

            elif item_type in {"mcp_list_tools", "mcp_call", "mcp_approval_request"}:
                native_tool_event = self._build_mcp_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

                if item_type == "mcp_approval_request":
                    approval_request_id = self._get_attr_or_item(item, "approval_request_id") or self._get_attr_or_item(
                        item, "id"
                    )
                    mcp_approval_requests.append(
                        {
                            "approval_request_id": approval_request_id,
                            "server_label": self._get_attr_or_item(item, "server_label"),
                            "name": self._get_attr_or_item(item, "name"),
                            "arguments": self._parse_jsonish_payload(self._get_attr_or_item(item, "arguments")),
                        }
                    )

            elif item_type in {"shell_call", "shell_call_output"}:
                native_tool_event = self._build_shell_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type == "computer_call":
                native_tool_event = self._build_computer_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type == "code_interpreter_call":
                native_tool_event = self._build_code_interpreter_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

            elif item_type == "image_generation_call":
                native_tool_event = self._build_image_generation_native_tool_event(item)
                if native_tool_event:
                    native_tool_events.append(native_tool_event)

                image_found = self._append_image_generation_content_parts(item, content_parts)
                if not image_found:
                    logger.warning("[OpenAI] ⚠️ Image generation call but no image data found")

            elif item_type in TIMING_ITEM_TYPES:
                timing_part = build_timing_content_part(
                    item,
                    provider_name=self._native_provider_name(),
                    get=self._get_attr_or_item,
                    response_id=response_id if isinstance(response_id, str) else None,
                )
                if timing_part is not None:
                    content_parts.append(timing_part)

        # output_text가 최상위에 있는 경우 처리
        if not content_parts and not skipped_non_user_visible_message:
            fallback_text = self._get_attr_or_item(response, "output_text")
            if fallback_text and not self._is_non_user_visible_responses_message_item(response):
                content_parts.append(fallback_text)

        content = self._finalize_assistant_content_parts(content_parts)
        metadata = None
        timing_summary = summarize_timing_items(output_items, get=self._get_attr_or_item)
        if timing_summary:
            metadata = {"persistent_reasoning": timing_summary}
        response_sources = self._normalize_web_search_sources(self._get_attr_or_item(response, "sources"))
        if response_sources:
            web_search_events = [
                event
                for event in native_tool_events
                if isinstance(event, dict) and event.get("tool_name") == "web_search"
            ]
            if web_search_events:
                data = web_search_events[-1].setdefault("data", {})
                if isinstance(data, dict):
                    existing_sources = data.get("sources") if isinstance(data.get("sources"), list) else []
                    seen_urls = {str(source.get("url") or "") for source in existing_sources if isinstance(source, dict)}
                    data["sources"] = [
                        *existing_sources,
                        *[source for source in response_sources if str(source.get("url") or "") not in seen_urls],
                    ]
                    data["source_count"] = len(data["sources"])
            else:
                native_tool_events.append({
                    "type": "native_tool_result",
                    "tool_name": "web_search",
                    "provider": self._native_provider_name(),
                    "data": {
                        "status": "completed",
                        "sources": response_sources,
                        "source_count": len(response_sources),
                    },
                })

        if native_tool_events:
            if metadata is None:
                metadata = {}
            metadata["native_tools"] = native_tool_events
        if mcp_approval_requests:
            if metadata is None:
                metadata = {}
            metadata["mcp_approval_requests"] = mcp_approval_requests
        citations = self._normalize_response_citations(self._get_attr_or_item(response, "citations"))
        if citations:
            if metadata is None:
                metadata = {}
            metadata["citations"] = citations
        # Citation/file annotations are owned by their text content parts.
        # Do not duplicate them in root metadata; persistence and Studio rebuild
        # consume the annotated UCF text part as the durable SSOT.

        service_tier = self._get_attr_or_item(response, "service_tier")
        if isinstance(service_tier, str) and service_tier.strip():
            if metadata is None:
                metadata = {}
            metadata["service_tier"] = service_tier.strip()

        # ✅ Usage Logging
        usage = self._get_attr_or_item(response, "usage")
        if usage:
            if metadata is None:
                metadata = {}

            metadata["usage"] = self._normalize_response_usage(usage)
            usage_reporting = self._response_usage_reporting(usage)
            if usage_reporting:
                metadata[USAGE_REPORTING_KEY] = usage_reporting
            pricing_conditions = self._observe_pricing_conditions()
            if pricing_conditions:
                metadata["request_pricing_conditions"] = pricing_conditions

            usage_metadata = metadata["usage"]
            usage_input_tokens = usage_metadata.get("input_tokens", usage_metadata.get("prompt_tokens", 0))
            usage_output_tokens = usage_metadata.get("output_tokens", usage_metadata.get("completion_tokens", 0))
            usage_total_tokens = usage_metadata.get("total_tokens", 0)

            if metadata["usage"].get("cached_tokens", 0) > 0:
                logger.info(
                    f"[OpenAI Usage] 💰 CACHE HIT! "
                    f"Input: {usage_input_tokens} (Cached: {usage_metadata.get('cached_tokens', 0)}), Output: {usage_output_tokens}, Total: {usage_total_tokens}"
                )
            else:
                logger.debug(
                    f"[OpenAI Usage] Input: {usage_input_tokens}, Output: {usage_output_tokens}, Total: {usage_total_tokens}"
                )

        return content, tool_calls if tool_calls else None, metadata if metadata else None

    def _extract_reasoning_from_event(self, event: Any) -> str | None:
        """Best-effort reasoning extraction from Responses API streaming events."""
        if not event:
            return None

        delta_payload = self._get_attr_or_item(event, "delta")
        if delta_payload:
            summary = self._extract_reasoning_summary(delta_payload)
            if summary:
                return summary

        reasoning_payload = self._get_attr_or_item(event, "reasoning")
        if reasoning_payload:
            summary = self._extract_reasoning_summary(reasoning_payload)
            if summary:
                return summary

        if self._get_attr_or_item(event, "type", "").startswith("response.reasoning"):
            event_summary = self._extract_reasoning_summary(event)
            if event_summary:
                return event_summary
            delta_text = self._get_attr_or_item(event, "delta.text") or self._get_attr_or_item(event, "delta")
            if isinstance(delta_text, str) and delta_text:
                return delta_text
            text = self._get_attr_or_item(event, "text")
            if isinstance(text, str) and text:
                return text

        return None
