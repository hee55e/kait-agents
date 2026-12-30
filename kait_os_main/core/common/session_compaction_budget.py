from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.history_compaction import project_prompt_messages_for_model
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_payload_kind,
)
from kait_os_main.core.common.session_compaction_runtime import (
    extract_history_order_from_prompt_message,
    serialize_compaction_role,
)
from kait_os_main.core.common.message_token_cache import (
    MessageTokenCache,
    get_shared_message_token_cache,
)
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter

if TYPE_CHECKING:
    from kait_os_main.core.llm_direct import Message


class SessionCompactionBudgetManager:
    DEFAULT_UNBOUNDED_INPUT_TOKENS = 2_000_000
    LEGACY_DEFAULT_INPUT_TOKENS = 128_000
    _PROMPT_LIMIT_KEYS: tuple[str, ...] = ("input_token_limit", "max_input_tokens", "prompt_token_limit")
    _CONTEXT_WINDOW_KEYS: tuple[str, ...] = ("context_window",)
    _TOKEN_CACHE: "MessageTokenCache" | None = None
    RUNTIME_EXECUTOR_CONFIG = RuntimeExecutorConfig

    def __init__(self) -> None:
        self._prompt_token_counter: PromptTokenCounter | None = None

    @classmethod
    def get_token_cache(cls) -> "MessageTokenCache":
        if cls._TOKEN_CACHE is None:
            cls._TOKEN_CACHE = get_shared_message_token_cache(maxsize=10000)
        return cls._TOKEN_CACHE

    def ensure_prompt_token_counter(self, model_name: str, *, provider: str | None = None) -> PromptTokenCounter:
        if (self._prompt_token_counter is None
                or getattr(self._prompt_token_counter, "model", None) != model_name
                or getattr(self._prompt_token_counter, "provider", None) != provider):
            self._prompt_token_counter = PromptTokenCounter(model=model_name, provider=provider)
        return self._prompt_token_counter

    @staticmethod
    def parse_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            normalized = stripped.replace(",", "").replace("_", "")
            try:
                return int(float(normalized))
            except ValueError:
                return None
        return None

    @staticmethod
    def _is_active_compaction_boundary_message(message: "Message") -> bool:
        return has_compaction_summary_payload_kind(getattr(message, "metadata", None))

    @classmethod
    def _collect_positive_limits(cls, source: Any, keys: tuple[str, ...]) -> list[int]:
        if not isinstance(source, dict):
            return []
        collected: list[int] = []
        for key in keys:
            candidate = cls.parse_int(source.get(key))
            if candidate and candidate > 0:
                collected.append(candidate)
        return collected

    @staticmethod
    def _get_token_settings(processor_config: dict[str, Any], llm_provider: dict[str, Any]) -> dict[str, Any]:
        token_settings = processor_config.get("token_settings")
        if isinstance(token_settings, dict):
            return token_settings
        nested_token_settings = llm_provider.get("token_settings")
        if isinstance(nested_token_settings, dict):
            return nested_token_settings
        return {}

    @classmethod
    def _resolve_explicit_prompt_limit(
        cls,
        processor_config: dict[str, Any],
    ) -> tuple[int | None, str | None]:
        llm_provider = processor_config.get("llm_provider")
        llm_provider = llm_provider if isinstance(llm_provider, dict) else {}
        token_settings = cls._get_token_settings(processor_config, llm_provider)
        token_budget = processor_config.get("token_budget")
        token_budget = token_budget if isinstance(token_budget, dict) else {}

        source_chain: tuple[tuple[str, dict[str, Any]], ...] = (
            ("token_settings", token_settings),
            ("root", processor_config),
            ("llm_provider", llm_provider),
            ("legacy_token_budget", token_budget),
        )

        resolved_limit: int | None = None
        resolved_source: str | None = None
        for source_name, source_payload in source_chain:
            limits = cls._collect_positive_limits(source_payload, cls._PROMPT_LIMIT_KEYS)
            if not limits:
                continue
            source_limit = min(limits)
            if resolved_limit is None:
                resolved_limit = source_limit
                resolved_source = source_name
        return resolved_limit, resolved_source

    def has_explicit_prompt_limit(self, processor_config: dict[str, Any]) -> bool:
        explicit_limit, _ = self._resolve_explicit_prompt_limit(processor_config)
        return bool(explicit_limit)

    def resolve_input_token_limit(self, processor_config: dict[str, Any]) -> int | None:
        llm_provider = processor_config.get("llm_provider") or {}
        token_settings = self._get_token_settings(processor_config, llm_provider)

        explicit_limit, _ = self._resolve_explicit_prompt_limit(processor_config)
        if explicit_limit:
            return explicit_limit

        for source_payload in (token_settings, processor_config, llm_provider):
            context_window_limits = self._collect_positive_limits(source_payload, self._CONTEXT_WINDOW_KEYS)
            if context_window_limits:
                return min(context_window_limits)

        runtime_limit = self.parse_int(getattr(type(self).RUNTIME_EXECUTOR_CONFIG, "MAX_INPUT_TOKENS", None))
        env_runtime_limit = os.getenv("EXECUTOR_MAX_INPUT_TOKENS")
        if runtime_limit and runtime_limit > 0:
            if env_runtime_limit is not None:
                return runtime_limit
            if runtime_limit == self.LEGACY_DEFAULT_INPUT_TOKENS:
                return self.DEFAULT_UNBOUNDED_INPUT_TOKENS
            return runtime_limit
        return self.DEFAULT_UNBOUNDED_INPUT_TOKENS

    def resolve_output_reserve(self, processor_config: dict[str, Any]) -> int | None:
        llm_provider = processor_config.get("llm_provider") or {}
        token_settings = self._get_token_settings(processor_config, llm_provider)
        for key in ("output_token_limit", "max_output_tokens", "max_completion_tokens", "max_tokens"):
            reserve = self.parse_int(processor_config.get(key))
            if reserve and reserve > 0:
                return reserve
            reserve = self.parse_int(token_settings.get(key))
            if reserve and reserve > 0:
                return reserve
            reserve = self.parse_int(llm_provider.get(key))
            if reserve and reserve > 0:
                return reserve

        env_reserve = os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS")
        reserve = self.parse_int(env_reserve)
        if reserve and reserve > 0:
            return reserve
        return None

    @staticmethod
    def _resolve_prompt_budget(input_limit: int, reserve: int) -> int:
        prompt_budget = input_limit - reserve if reserve and reserve < input_limit else input_limit
        minimum_budget = max(int(input_limit * 0.25), 512)
        if prompt_budget < minimum_budget:
            prompt_budget = min(input_limit, minimum_budget)
        return prompt_budget

    def resolve_prompt_budget(
        self,
        processor_config: dict[str, Any],
        *,
        input_limit: int | None = None,
        reserve: int | None = None,
    ) -> int | None:
        resolved_input_limit = (
            input_limit
            if isinstance(input_limit, int) and input_limit > 0
            else self.resolve_input_token_limit(processor_config)
        )
        if not resolved_input_limit:
            return None
        if self.has_explicit_prompt_limit(processor_config):
            return resolved_input_limit
        resolved_reserve = (
            reserve
            if isinstance(reserve, int) and reserve > 0
            else (self.resolve_output_reserve(processor_config) or 0)
        )
        return self._resolve_prompt_budget(resolved_input_limit, resolved_reserve)

    @staticmethod
    def _message_tool_calls(message: Any) -> list[dict[str, Any]]:
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls is None and isinstance(message, dict):
            tool_calls = message.get("tool_calls")
        return [item for item in tool_calls if isinstance(item, dict)] if isinstance(tool_calls, list) else []

    @staticmethod
    def _message_tool_call_id(message: Any) -> str | None:
        tool_call_id = getattr(message, "tool_call_id", None)
        if tool_call_id is None and isinstance(message, dict):
            tool_call_id = message.get("tool_call_id")
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            return tool_call_id.strip()
        return None

    @classmethod
    def _extract_tool_call_ids(cls, message: Any) -> set[str]:
        tool_call_ids: set[str] = set()
        for tool_call in cls._message_tool_calls(message):
            call_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
            if isinstance(call_id, str) and call_id.strip():
                tool_call_ids.add(call_id.strip())
        return tool_call_ids

    @classmethod
    def _collect_orphaned_tool_call_ids(
        cls,
        history_messages: list["Message"],
        *,
        cutoff_order: int | None,
    ) -> set[str]:
        if not history_messages or not isinstance(cutoff_order, int) or cutoff_order <= 0:
            return set()
        orphaned_tool_call_ids: set[str] = set()
        for message in history_messages:
            if serialize_compaction_role(getattr(message, "role", None)) != "assistant":
                continue
            history_order = extract_history_order_from_prompt_message(message)
            if not isinstance(history_order, int) or history_order > cutoff_order:
                continue
            orphaned_tool_call_ids.update(cls._extract_tool_call_ids(message))
        return orphaned_tool_call_ids

    @classmethod
    def apply_active_compaction_boundary(cls, messages: list["Message"]) -> int:
        if not messages:
            return 0

        projected_messages = project_prompt_messages_for_model(list(messages))

        summary_index = next(
            (
                idx
                for idx, message in enumerate(projected_messages)
                if cls._is_active_compaction_boundary_message(message)
            ),
            -1,
        )
        if summary_index > 0:
            summary_message = projected_messages[summary_index]
            orphaned_tool_call_ids = cls._collect_orphaned_tool_call_ids(
                projected_messages,
                cutoff_order=extract_history_order_from_prompt_message(summary_message),
            )
            if orphaned_tool_call_ids:
                assistant_repair: list["Message"] = []
                matched_tool_results: list["Message"] = []
                trailing_messages: list["Message"] = []
                for idx, message in enumerate(projected_messages):
                    if idx == summary_index:
                        continue
                    role = serialize_compaction_role(getattr(message, "role", None))
                    if role == "assistant":
                        tool_call_ids = cls._extract_tool_call_ids(message)
                        if tool_call_ids & orphaned_tool_call_ids:
                            assistant_repair.append(message)
                            continue
                    if role == "tool":
                        tool_call_id = cls._message_tool_call_id(message)
                        if tool_call_id and tool_call_id in orphaned_tool_call_ids:
                            matched_tool_results.append(message)
                            continue
                    trailing_messages.append(message)
                if assistant_repair or matched_tool_results:
                    projected_messages = [
                        *projected_messages[:summary_index],
                        summary_message,
                        *assistant_repair,
                        *matched_tool_results,
                        *trailing_messages,
                    ]

        removed_count = max(len(messages) - len(projected_messages), 0)
        sequence_changed = len(messages) != len(projected_messages) or any(
            before is not after for before, after in zip(messages, projected_messages)
        )
        if sequence_changed:
            messages.clear()
            messages.extend(projected_messages)
        return removed_count


__all__ = ["SessionCompactionBudgetManager"]
