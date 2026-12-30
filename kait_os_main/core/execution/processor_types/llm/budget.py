"""
Token Budget Manager for LLMProcessorType

Handles token counting, budget enforcement, and message trimming.
Extracted from llm.py for single responsibility.
"""

import json
import logging
import re
import time
from typing import Any, Optional, TYPE_CHECKING

from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.history_compaction import project_prompt_messages_for_model
from kait_os_main.core.common.session_compaction_budget import SessionCompactionBudgetManager
from kait_os_main.core.execution.processor_types.llm.budget_parts import (
    ReceiptFoldState,
    SegmentPriorityTrimmer,
    TurnBlockHistoryTrimmer,
    resolve_history_trim_strategies,
)
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter

if TYPE_CHECKING:
    from kait_os_main.core.execution.caching.message_token_cache import MessageTokenCache
    from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)


class TokenBudgetManager(SessionCompactionBudgetManager):
    """
    Manages token budget enforcement for LLM processors.

    Responsibilities:
    - Parse token limits from config
    - Count tokens in messages
    - Trim messages to fit within budget
    """

    def __init__(self) -> None:
        super().__init__()
        # Per-manager fold state so receipts decay monotonically across the
        # per-call prompt reprojections of one recursion (the projection drops
        # in-message trim metadata every LLM call). One manager instance lives
        # on one LLM orchestrator, scoping fold stability to that processor.
        self._fold_registry = ReceiptFoldState()

    RUNTIME_EXECUTOR_CONFIG = RuntimeExecutorConfig

    _GENERIC_PROMPT_OVERFLOW_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"\binput\s+exceeds\s+the\s+context\s+window\b", re.IGNORECASE),
        re.compile(r"\bexceeds\s+the\s+context\s+window\b", re.IGNORECASE),
        re.compile(r"\bcontext\s+window\s+of\s+this\s+model\b", re.IGNORECASE),
        re.compile(r"\binput\s+is\s+too\s+large\b", re.IGNORECASE),
        re.compile(r"\bmaximum\s+context\s+length\b", re.IGNORECASE),
    )

    _PROMPT_OVERFLOW_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"prompt\s+is\s+too\s+long:\s*(?P<used>\d+)\s*tokens?\s*>\s*(?P<limit>\d+)", re.IGNORECASE),
        re.compile(
            r"maximum\s+context\s+length\s+is\s*(?P<limit>\d+)\s*tokens?.*requested\s*(?P<used>\d+)\s*tokens?",
            re.IGNORECASE,
        ),
        re.compile(
            r"maximum\s+context\s+length\s+is\s*(?P<limit>\d+)\s*tokens?.*resulted\s+in\s*(?P<used>\d+)\s*tokens?",
            re.IGNORECASE,
        ),
        # DeepSeek V4 (custom provider) wording: "maximum context length is N tokens.
        # However, your prompt contains M input tokens, which exceeds this limit".
        re.compile(
            r"maximum\s+context\s+length\s+is\s*(?P<limit>\d+)\s*tokens?.*contains\s*(?P<used>\d+)\s*(?:input\s+)?tokens?",
            re.IGNORECASE,
        ),
        re.compile(
            r"requested\s*(?P<used>\d+)\s*tokens?.*maximum\s+context\s+length\s+is\s*(?P<limit>\d+)\s*tokens?",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?P<used>\d+)\s*tokens?\s*>\s*(?P<limit>\d+)\s*(?:maximum|max(?:imum)?|token\s+limit)",
            re.IGNORECASE,
        ),
    )

    # Anthropic rejects requests where input_tokens + max_tokens exceeds the
    # context window with a combined-arithmetic message; parse both terms so
    # overflow recovery can trim the prompt below (limit - max_tokens).
    _COMBINED_INPUT_MAX_TOKENS_OVERFLOW_PATTERN: re.Pattern[str] = re.compile(
        r"input\s+length\s+and\s+`?max_tokens`?\s+exceed\s+context\s+limit:\s*"
        r"(?P<input>\d+)\s*\+\s*(?P<max>\d+)\s*>\s*(?P<limit>\d+)",
        re.IGNORECASE,
    )

    _TOP_TOKEN_CONTRIBUTOR_LIMIT = 8
    # Keep previews short and intentionally hide inline data-url/base64 bodies;
    # this warning is for locator forensics, not payload exfiltration.
    _TOP_TOKEN_CONTRIBUTOR_PREVIEW_CHARS = 160
    _TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT = 12
    _PROMPT_OVER_BUDGET_WARNING_INTERVAL_SECONDS = 300.0
    _prompt_over_budget_warning_at: dict[tuple[str, str, int], float] = {}
    _prompt_over_budget_warning_suppressed_counts: dict[tuple[str, str, int], int] = {}
    # Keys that already emitted their first-episode WARNING. While an overflow
    # episode persists (steady-state per-call reprojection of a long recursion),
    # later emissions downgrade to a compact INFO line: the oscillation is the
    # designed non-durable trim cycle, not a fault. A within-budget prompt for
    # the same key closes the episode so a NEW overflow warns loudly again.
    _prompt_over_budget_warned_keys: set[tuple[str, str, int]] = set()
    _RAW_BLOB_KEYS = frozenset(
        {
            "content_base64",
            "base64",
            "b64",
            "b64_json",
            "image_base64",
            "audio_base64",
            "video_base64",
            "binary",
            "bytes",
            "blob",
            "raw_bytes",
            "file_data",
        }
    )
    _LOCAL_MEDIA_REFERENCE_MARKERS = (
        "/files/attachments/",
        "/api/v1/image-search/assets/",
        "/api/v1/video-search/assets/",
        "/api/v1/audio-search/assets/",
    )

    # Class-level token cache (shared across instances)
    _token_cache: Optional["MessageTokenCache"] = None

    @classmethod
    def get_token_cache(cls) -> "MessageTokenCache":
        """Get singleton token cache instance."""
        if cls._token_cache is None:
            from kait_os_main.core.execution.caching.message_token_cache import get_shared_message_token_cache
            cls._token_cache = get_shared_message_token_cache(maxsize=10000)
            logger.info("[TokenBudgetManager] Bound shared MessageTokenCache (maxsize=10000)")
        return cls._token_cache

    @classmethod
    def _normalize_active_compaction_boundary(cls, messages: list["Message"]) -> list["Message"]:
        return project_prompt_messages_for_model(list(messages))

    @staticmethod
    def _extract_preserved_and_history(messages: list["Message"]) -> tuple[list["Message"], list["Message"]]:
        if not messages:
            return [], []

        preserved_messages: list["Message"] = []
        if messages[0].role == "system":
            preserved_messages.append(messages[0])
            history_messages = messages[1:]
        else:
            history_messages = list(messages)

        if history_messages and history_messages[-1].role == "user":
            preserved_messages.append(history_messages.pop(-1))
        return preserved_messages, history_messages

    @classmethod
    def _trim_history_messages(
        cls,
        history_messages: list["Message"],
        remaining_budget: int,
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
        trim_strategies: tuple[str, ...] | None = None,
        processor_name: str | None = None,
        processor_config: dict[str, Any] | None = None,
        fold_registry: ReceiptFoldState | None = None,
    ) -> tuple[list["Message"], int]:
        original_history = list(history_messages)
        strategy_pipeline = tuple(trim_strategies or ("segment_priority", "turn_block"))
        working_history = list(history_messages)
        working_tokens = cls._count_history_tokens(working_history, token_cache, token_counter)

        for strategy in strategy_pipeline:
            if working_tokens <= remaining_budget:
                break

            if strategy == "segment_priority":
                trimmer = SegmentPriorityTrimmer(
                    token_cache=token_cache,
                    token_counter=token_counter,
                    processor_name=processor_name,
                    processor_config=processor_config,
                    fold_registry=fold_registry,
                )
                segment_trim_started_at = time.perf_counter()
                segment_trim_result = trimmer.compact(history_messages=working_history, remaining_budget=remaining_budget)
                segment_trim_duration_ms = max(0, int((time.perf_counter() - segment_trim_started_at) * 1000))
                if segment_trim_result.compacted_steps > 0:
                    logger.info(
                        "[TokenBudgetManager] Segment-priority history trim applied %s step(s).",
                        segment_trim_result.compacted_steps,
                    )
                logger.info(
                    "[LatencyProbe] probe=segment_priority_trim duration_ms=%d strategy=%s original_history_count=%d trimmed_history_count=%d total_tokens=%d remaining_budget=%d overage_tokens=%d target_gain_tokens=%d actual_gain_tokens=%d phase_plan=%s executed_phases=%s compacted_steps=%d compacted_by_kind=%s compacted_by_level=%s protected_count=%d candidate_count=%d receipt_merge_count=%d message_count_delta=%d semantic_receipt_count=%d hollow_snapshot_count=%d bare_snapshot_marker_count=%d restored_folds=%d stopped_reason=%s",
                    segment_trim_duration_ms,
                    strategy,
                    len(working_history),
                    len(segment_trim_result.history_messages),
                    segment_trim_result.total_tokens,
                    remaining_budget,
                    segment_trim_result.overage_tokens,
                    segment_trim_result.target_gain_tokens,
                    segment_trim_result.actual_gain_tokens,
                    [item.__dict__ for item in segment_trim_result.phase_plan],
                    segment_trim_result.executed_phases,
                    segment_trim_result.compacted_steps,
                    segment_trim_result.compacted_by_kind,
                    segment_trim_result.compacted_by_level,
                    segment_trim_result.protected_count,
                    segment_trim_result.candidate_count,
                    segment_trim_result.receipt_merge_count,
                    segment_trim_result.message_count_delta,
                    segment_trim_result.semantic_receipt_count,
                    segment_trim_result.hollow_snapshot_count,
                    segment_trim_result.bare_snapshot_marker_count,
                    segment_trim_result.restored_folds,
                    segment_trim_result.stopped_reason,
                )
                working_history = segment_trim_result.history_messages
                working_tokens = segment_trim_result.total_tokens
                continue

            if strategy == "turn_block":
                block_trimmer = TurnBlockHistoryTrimmer(token_cache=token_cache, token_counter=token_counter)
                block_trim_started_at = time.perf_counter()
                block_trim_result = block_trimmer.trim(
                    history_messages=working_history,
                    remaining_budget=remaining_budget,
                )
                block_trim_duration_ms = max(0, int((time.perf_counter() - block_trim_started_at) * 1000))
                if block_trim_result.dropped_blocks > 0:
                    logger.info(
                        "[TokenBudgetManager] Turn-block trim dropped %s block(s).",
                        block_trim_result.dropped_blocks,
                    )
                logger.info(
                    "[LatencyProbe] probe=turn_block_trim duration_ms=%d strategy=%s original_history_count=%d trimmed_history_count=%d total_tokens=%d remaining_budget=%d dropped_blocks=%d overdrop_tokens=%d stopped_reason=%s",
                    block_trim_duration_ms,
                    strategy,
                    len(working_history),
                    len(block_trim_result.history_messages),
                    block_trim_result.total_tokens,
                    remaining_budget,
                    block_trim_result.dropped_blocks,
                    block_trim_result.overdrop_tokens,
                    block_trim_result.stopped_reason,
                )
                working_history = block_trim_result.history_messages
                working_tokens = block_trim_result.total_tokens
                continue

        final_history = working_history

        cohesive_history, cohesive_tokens, _ = cls._enforce_turn_pair_cohesion(
            original_history=original_history,
            trimmed_history=final_history,
            token_cache=token_cache,
            token_counter=token_counter,
        )
        if cohesive_history:
            return cohesive_history, cohesive_tokens

        recovered_user_history, recovered_tokens = cls._recover_latest_user_message_within_budget(
            history_messages=original_history,
            remaining_budget=remaining_budget,
            token_cache=token_cache,
            token_counter=token_counter,
        )
        if recovered_user_history:
            return recovered_user_history, recovered_tokens

        return cohesive_history, cohesive_tokens

    @classmethod
    def _split_history_into_turn_blocks(
        cls,
        history_messages: list["Message"],
    ) -> list[list["Message"]]:
        """
        history를 user 기준 turn block으로 분리한다.

        block 규칙:
        - user가 나오면 새 block 시작
        - user 이전 프리앰블(assistant/tool)은 메시지 단위 block으로 분리
          (all-or-nothing 드랍을 피하기 위함)
        """
        blocks: list[list["Message"]] = []
        current_block: list["Message"] = []
        seen_user = False

        for message in history_messages:
            role = cls._message_role(message)
            if role == "user":
                if current_block:
                    blocks.append(current_block)
                current_block = [message]
                seen_user = True
                continue

            if not seen_user:
                blocks.append([message])
                continue
            if not current_block:
                current_block = [message]
            else:
                current_block.append(message)

        if current_block:
            blocks.append(current_block)
        return blocks

    @classmethod
    def _trim_history_by_turn_blocks(
        cls,
        *,
        history_messages: list["Message"],
        remaining_budget: int,
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
    ) -> tuple[list["Message"], int]:
        trimmer = TurnBlockHistoryTrimmer(token_cache=token_cache, token_counter=token_counter)
        result = trimmer.trim(history_messages=history_messages, remaining_budget=remaining_budget)
        return result.history_messages, result.total_tokens

    @staticmethod
    def _build_final_messages(
        preserved_messages: list["Message"], final_history: list["Message"]
    ) -> list["Message"]:
        trailing_preserved = list(preserved_messages)
        final_messages: list["Message"] = []
        if trailing_preserved and trailing_preserved[0].role == "system":
            final_messages.append(trailing_preserved.pop(0))
        final_messages.extend(final_history)
        final_messages.extend(trailing_preserved)
        return final_messages

    @classmethod
    def _contains_user_message(cls, messages: list["Message"]) -> bool:
        return any(cls._message_role(message) == "user" for message in messages)

    @staticmethod
    def _message_role(message: Any) -> str:
        if hasattr(message, "role"):
            return str(getattr(message, "role") or "")
        if isinstance(message, dict):
            return str(message.get("role") or "")
        return ""

    @staticmethod
    def _count_history_tokens(
        history_messages: list["Message"],
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
    ) -> int:
        return token_cache.count_messages_tokens(history_messages, token_counter)

    @classmethod
    def _has_user_message(cls, history_messages: list["Message"]) -> bool:
        return any(cls._message_role(message) == "user" for message in history_messages)

    @classmethod
    def _enforce_turn_pair_cohesion(
        cls,
        *,
        original_history: list["Message"],
        trimmed_history: list["Message"],
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
    ) -> tuple[list["Message"], int, int]:
        """
        트림 결과가 "유저 없이 AI/도구만 남는 고아 상태"가 되지 않도록 보정한다.

        규칙:
        - 원본 history에 user가 없으면 기존 결과 유지 (시스템/부트스트랩 대화 호환)
        - 원본 history에 user가 있었는데 결과에 user가 하나도 없으면 history 전체 제거
        - 결과 맨 앞이 user가 아닐 경우, 첫 user 이전 메시지는 제거
        """
        if not trimmed_history:
            return [], 0, 0

        if not cls._has_user_message(original_history):
            return (
                list(trimmed_history),
                cls._count_history_tokens(trimmed_history, token_cache, token_counter),
                0,
            )

        first_user_idx: int | None = None
        for idx, message in enumerate(trimmed_history):
            if cls._message_role(message) == "user":
                first_user_idx = idx
                break

        if first_user_idx is None:
            return [], 0, len(trimmed_history)

        if first_user_idx == 0:
            return (
                list(trimmed_history),
                cls._count_history_tokens(trimmed_history, token_cache, token_counter),
                0,
            )

        cohesive = list(trimmed_history[first_user_idx:])
        cohesive_tokens = cls._count_history_tokens(cohesive, token_cache, token_counter)
        return cohesive, cohesive_tokens, first_user_idx

    @classmethod
    def _recover_latest_user_message_within_budget(
        cls,
        *,
        history_messages: list["Message"],
        remaining_budget: int,
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
    ) -> tuple[list["Message"], int]:
        """
        트림 결과가 비어버린 경우, 최신 user 메시지 1개는 가능한 한 복구해 현재 턴 의도를 보존한다.
        """
        if remaining_budget <= 0:
            return [], 0

        latest_user_message = None
        for message in reversed(history_messages):
            if cls._message_role(message) == "user":
                latest_user_message = message
                break

        if latest_user_message is None:
            return [], 0

        user_only = [latest_user_message]
        user_tokens = cls._count_history_tokens(user_only, token_cache, token_counter)
        if user_tokens > remaining_budget:
            return [], 0
        return user_only, user_tokens

    @classmethod
    def extract_prompt_overflow_details(cls, error: BaseException | str | Any) -> dict[str, int] | None:
        """
        Provider 에러 메시지에서 prompt overflow(used/limit)를 추출.

        Returns:
            {"used_tokens": int, "limit_tokens": int} 또는 None
        """
        if error is None:
            return None

        error_text = str(error)
        if not error_text:
            return None

        normalized = " ".join(error_text.split())

        combined_match = cls._COMBINED_INPUT_MAX_TOKENS_OVERFLOW_PATTERN.search(normalized)
        if combined_match:
            try:
                input_tokens = int(combined_match.group("input"))
                max_tokens = int(combined_match.group("max"))
                limit_tokens = int(combined_match.group("limit"))
            except (TypeError, ValueError):
                input_tokens = max_tokens = limit_tokens = 0
            if input_tokens > 0 and limit_tokens > 0:
                return {"used_tokens": input_tokens + max_tokens, "limit_tokens": limit_tokens}

        for pattern in cls._PROMPT_OVERFLOW_PATTERNS:
            match = pattern.search(normalized)
            if not match:
                continue
            try:
                used_tokens = int(match.group("used"))
                limit_tokens = int(match.group("limit"))
            except (TypeError, ValueError):
                continue
            if used_tokens > 0 and limit_tokens > 0:
                return {"used_tokens": used_tokens, "limit_tokens": limit_tokens}

        return None

    @classmethod
    def is_prompt_overflow_error(cls, error: BaseException | str | Any) -> bool:
        if cls.extract_prompt_overflow_details(error) is not None:
            return True
        if error is None:
            return False
        error_text = str(error)
        if not error_text:
            return False
        normalized = " ".join(error_text.split())
        return any(pattern.search(normalized) for pattern in cls._GENERIC_PROMPT_OVERFLOW_PATTERNS)

    @classmethod
    def generic_prompt_overflow_limit(
        cls,
        configured_budget: int | None,
        processor_config: dict[str, Any] | None = None,
    ) -> int | None:
        """Resolve operator-configured retry budget for numeric-less overflow errors.

        This deliberately does not infer a provider limit from a generic
        "context window" error. A retry budget is returned only when an
        explicit config value is present, so provider limits are never
        fabricated from hidden heuristics.
        """
        if not isinstance(configured_budget, int) or configured_budget <= 1:
            return None
        for source in cls._generic_overflow_config_scopes(processor_config):
            for key in (
                "generic_prompt_overflow_fallback_limit",
                "generic_overflow_fallback_limit",
                "numericless_prompt_overflow_retry_budget",
                "prompt_overflow_retry_budget",
            ):
                parsed = cls.parse_int(source.get(key))
                if parsed and parsed > 0:
                    return min(parsed, configured_budget)
        return None

    @staticmethod
    def _generic_overflow_config_scopes(
        processor_config: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], ...]:
        config = processor_config if isinstance(processor_config, dict) else {}
        token_settings = config.get("token_settings")
        token_settings = token_settings if isinstance(token_settings, dict) else {}
        llm_provider = config.get("llm_provider")
        llm_provider = llm_provider if isinstance(llm_provider, dict) else {}
        provider_token_settings = llm_provider.get("token_settings")
        provider_token_settings = provider_token_settings if isinstance(provider_token_settings, dict) else {}
        return (token_settings, config, provider_token_settings, llm_provider)

    @staticmethod
    def _message_content_for_diagnostics(message: Any) -> Any:
        if hasattr(message, "content"):
            return getattr(message, "content")
        if isinstance(message, dict):
            return message.get("content")
        return None

    @staticmethod
    def _message_metadata_for_diagnostics(message: Any) -> dict[str, Any]:
        metadata = getattr(message, "metadata", None) if hasattr(message, "metadata") else None
        if metadata is None and isinstance(message, dict):
            metadata = message.get("metadata")
        return dict(metadata) if isinstance(metadata, dict) else {}

    @staticmethod
    def _message_tool_calls_for_diagnostics(message: Any) -> list[Any]:
        tool_calls = getattr(message, "tool_calls", None) if hasattr(message, "tool_calls") else None
        if tool_calls is None and isinstance(message, dict):
            tool_calls = message.get("tool_calls")
        return tool_calls if isinstance(tool_calls, list) else []

    @staticmethod
    def _message_string_attr_for_diagnostics(message: Any, attr_name: str) -> str | None:
        value = getattr(message, attr_name, None) if hasattr(message, attr_name) else None
        if value is None and isinstance(message, dict):
            value = message.get(attr_name)
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    @classmethod
    def _sanitize_diagnostic_preview_text(cls, text: str) -> str:
        if "data:" in text and ";base64," in text:
            text = re.sub(
                r"data:[^\s,'\"]+;base64,[A-Za-z0-9+/=\r\n]+",
                lambda match: f"[data-url omitted {len(match.group(0))} chars]",
                text,
            )
        if len(text) >= 512:
            text = re.sub(
                r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{512,}={0,2}(?![A-Za-z0-9+/=])",
                lambda match: f"[base64 omitted {len(match.group(0))} chars]",
                text,
            )
        return text

    @classmethod
    def _safe_diagnostic_preview(cls, value: Any) -> str:
        try:
            text = extract_text(value)
        except Exception:
            text = ""
        if not isinstance(text, str) or not text.strip():
            if isinstance(value, str):
                text = value
            else:
                return ""
        text = " ".join(text.split())
        text = cls._sanitize_diagnostic_preview_text(text)
        if len(text) > cls._TOP_TOKEN_CONTRIBUTOR_PREVIEW_CHARS:
            return text[: cls._TOP_TOKEN_CONTRIBUTOR_PREVIEW_CHARS] + "…"
        return text

    @classmethod
    def _looks_like_base64_blob(cls, value: str, *, min_len: int = 512) -> bool:
        if not isinstance(value, str) or len(value) < min_len:
            return False
        compact = "".join(value.split())
        if len(compact) < min_len:
            return False
        if len(compact) % 4 == 1:
            return False
        return bool(re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", compact))

    @classmethod
    def _append_blob_hint(
        cls,
        hints: list[dict[str, Any]],
        *,
        path: str,
        kind: str,
        length: int | None = None,
        key: str | None = None,
    ) -> None:
        if len(hints) >= cls._TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT:
            return
        hint: dict[str, Any] = {"path": path, "kind": kind}
        if isinstance(length, int) and length >= 0:
            hint["length"] = length
        if key:
            hint["key"] = key
        hints.append(hint)

    @classmethod
    def _collect_payload_blob_hints(
        cls,
        value: Any,
        *,
        path: str = "$",
        hints: list[dict[str, Any]] | None = None,
        depth: int = 0,
        visited: set[int] | None = None,
    ) -> list[dict[str, Any]]:
        if hints is None:
            hints = []
        if visited is None:
            visited = set()
        if len(hints) >= cls._TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT or depth > 6:
            return hints

        if isinstance(value, str):
            if value.startswith("data:") and ";base64," in value:
                cls._append_blob_hint(hints, path=path, kind="data_url", length=len(value))
                return hints
            if ";base64," in value and "data:" in value:
                cls._append_blob_hint(hints, path=path, kind="embedded_data_url", length=len(value))
            elif cls._looks_like_base64_blob(value):
                if "base64" in path.lower():
                    cls._append_blob_hint(hints, path=path, kind="raw_blob_field", length=len(value), key="base64")
                else:
                    cls._append_blob_hint(hints, path=path, kind="base64_like", length=len(value))
            for marker in cls._LOCAL_MEDIA_REFERENCE_MARKERS:
                if marker in value:
                    cls._append_blob_hint(hints, path=path, kind="local_media_reference", length=len(value))
                    break
            return hints

        if isinstance(value, (bytes, bytearray, memoryview)):
            cls._append_blob_hint(hints, path=path, kind="binary", length=len(value))
            return hints

        if not isinstance(value, (dict, list, tuple)):
            return hints

        sequence_value = list(value) if isinstance(value, tuple) else value

        identity = id(value)
        if identity in visited:
            return hints
        visited.add(identity)

        if isinstance(sequence_value, dict):
            part_type = str(sequence_value.get("type") or "").strip().lower()
            if part_type in {"image", "image_url", "inline_data", "audio", "audio_url", "video", "video_url", "file", "file_url"}:
                cls._append_blob_hint(hints, path=path, kind=f"media_part:{part_type}")
            for key, item in list(sequence_value.items())[:80]:
                key_text = str(key)
                key_lower = key_text.strip().lower()
                child_path = f"{path}.{key_text}"
                if key_lower in cls._RAW_BLOB_KEYS and isinstance(item, (str, bytes, bytearray, memoryview)):
                    cls._append_blob_hint(
                        hints,
                        path=child_path,
                        kind="raw_blob_field",
                        length=len(item),
                        key=key_lower,
                    )
                    if len(hints) >= cls._TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT:
                        return hints
                cls._collect_payload_blob_hints(
                    item,
                    path=child_path,
                    hints=hints,
                    depth=depth + 1,
                    visited=visited,
                )
                if len(hints) >= cls._TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT:
                    return hints
            return hints

        for index, item in enumerate(sequence_value[:80]):
            cls._collect_payload_blob_hints(
                item,
                path=f"{path}[{index}]",
                hints=hints,
                depth=depth + 1,
                visited=visited,
            )
            if len(hints) >= cls._TOP_TOKEN_CONTRIBUTOR_BLOB_HINT_LIMIT:
                return hints
        return hints

    @classmethod
    def _summarize_content_shape(cls, content: Any) -> dict[str, Any]:
        summary: dict[str, Any] = {"type": type(content).__name__}
        if isinstance(content, list):
            summary["parts"] = len(content)
            part_type_counts: dict[str, int] = {}
            non_text_parts = 0
            for part in content:
                if not isinstance(part, dict):
                    part_type = type(part).__name__
                else:
                    part_type = str(part.get("type") or "dict").strip().lower() or "dict"
                part_type_counts[part_type] = part_type_counts.get(part_type, 0) + 1
                if part_type != "text":
                    non_text_parts += 1
            summary["part_types"] = part_type_counts
            summary["non_text_parts"] = non_text_parts
        elif isinstance(content, dict):
            summary["keys"] = [str(key) for key in list(content.keys())[:12]]
        elif isinstance(content, str):
            summary["chars"] = len(content)
        try:
            text = extract_text(content)
            if isinstance(text, str):
                summary["text_chars"] = len(text)
        except Exception:
            pass
        return summary

    @classmethod
    def _tool_call_names_for_diagnostics(cls, tool_calls: list[Any]) -> list[str]:
        names: list[str] = []
        for call in tool_calls[:8]:
            if not isinstance(call, dict):
                continue
            name = call.get("name")
            function_payload = call.get("function")
            if not name and isinstance(function_payload, dict):
                name = function_payload.get("name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        return names

    @classmethod
    def _build_token_contributor_record(
        cls,
        *,
        index: int,
        message: Any,
        tokens: int,
    ) -> dict[str, Any]:
        content = cls._message_content_for_diagnostics(message)
        tool_calls = cls._message_tool_calls_for_diagnostics(message)
        metadata = cls._message_metadata_for_diagnostics(message)
        blob_hints = cls._collect_payload_blob_hints(content)
        if tool_calls:
            cls._collect_payload_blob_hints(tool_calls, path="$.tool_calls", hints=blob_hints)

        record: dict[str, Any] = {
            "index": index,
            "role": cls._message_role(message) or "unknown",
            "tokens": tokens,
            "content": cls._summarize_content_shape(content),
        }
        name = cls._message_string_attr_for_diagnostics(message, "name")
        if name:
            record["name"] = name[:80]
        tool_call_id = cls._message_string_attr_for_diagnostics(message, "tool_call_id")
        if tool_call_id:
            record["tool_call_id"] = tool_call_id[:120]
        if tool_calls:
            record["tool_calls"] = {
                "count": len(tool_calls),
                "names": cls._tool_call_names_for_diagnostics(tool_calls),
            }
        if metadata:
            record["metadata_keys"] = [str(key) for key in list(metadata.keys())[:12]]
        if blob_hints:
            record["blob_hints"] = blob_hints
        preview = cls._safe_diagnostic_preview(content)
        if preview:
            record["text_preview"] = preview
        return record

    @classmethod
    def _should_log_prompt_over_budget_warning(
        cls,
        *,
        processor_name: str,
        reason: str | None,
        prompt_budget: int,
    ) -> tuple[bool, int]:
        key = (processor_name, reason or "", prompt_budget)
        now = time.monotonic()
        last_warned_at = cls._prompt_over_budget_warning_at.get(key)
        if (
            last_warned_at is not None
            and now - last_warned_at < cls._PROMPT_OVER_BUDGET_WARNING_INTERVAL_SECONDS
        ):
            cls._prompt_over_budget_warning_suppressed_counts[key] = (
                cls._prompt_over_budget_warning_suppressed_counts.get(key, 0) + 1
            )
            return False, 0

        suppressed_count = cls._prompt_over_budget_warning_suppressed_counts.pop(key, 0)
        cls._prompt_over_budget_warning_at[key] = now
        return True, suppressed_count

    @classmethod
    def _is_first_over_budget_emission(cls, *, processor_name: str, reason: str | None, prompt_budget: int) -> bool:
        key = (processor_name, reason or "", prompt_budget)
        if key in cls._prompt_over_budget_warned_keys:
            return False
        cls._prompt_over_budget_warned_keys.add(key)
        return True

    @classmethod
    def _close_over_budget_episode(cls, *, processor_name: str, reason: str | None, prompt_budget: int) -> None:
        key = (processor_name, reason or "", prompt_budget)
        cls._prompt_over_budget_warned_keys.discard(key)

    @classmethod
    def _log_top_token_contributors(
        cls,
        *,
        messages: list["Message"],
        token_cache: "MessageTokenCache",
        token_counter: PromptTokenCounter,
        processor_name: str,
        total_tokens: int,
        prompt_budget: int,
        usage_percent: float,
        reason: str | None = None,
        suppressed_count: int = 0,
    ) -> None:
        contributors: list[tuple[int, int, Any]] = []
        role_totals: dict[str, dict[str, int]] = {}
        for index, message in enumerate(messages):
            try:
                message_tokens = int(token_cache.count_messages_tokens([message], token_counter))
            except Exception as exc:
                logger.debug("[TokenBudgetTopContributors] failed to count message %s: %s", index, exc)
                continue
            role = cls._message_role(message) or "unknown"
            role_bucket = role_totals.setdefault(role, {"tokens": 0, "messages": 0})
            role_bucket["tokens"] += message_tokens
            role_bucket["messages"] += 1
            contributors.append((message_tokens, index, message))

        contributors.sort(key=lambda item: item[0], reverse=True)
        top = [
            cls._build_token_contributor_record(index=index, message=message, tokens=tokens)
            for tokens, index, message in contributors[: cls._TOP_TOKEN_CONTRIBUTOR_LIMIT]
        ]
        suppressed_suffix = (
            f" suppressed_since_last={suppressed_count}"
            if suppressed_count
            else ""
        )
        logger.warning(
            "[TokenBudgetTopContributors] processor=%s stage=pre_trim total_tokens=%s prompt_budget=%s usage_percent=%.1f reason=%s message_count=%s role_totals=%s top=%s%s",
            processor_name,
            total_tokens,
            prompt_budget,
            usage_percent,
            reason or "",
            len(messages),
            json.dumps(role_totals, ensure_ascii=False, sort_keys=True),
            json.dumps(top, ensure_ascii=False, sort_keys=True),
            suppressed_suffix,
        )

    def _trim_messages_to_prompt_budget(
        self,
        messages: list["Message"],
        model_name: str,
        processor_name: str,
        prompt_budget: int,
        *,
        processor_config: dict[str, Any] | None = None,
        log_within_budget: bool = True,
        reason: str | None = None,
        allow_drop_system: bool = False,
        messages_already_projected: bool = False,
    ) -> bool:
        """
        메시지를 주어진 prompt budget으로 강제 트림.

        Returns:
            True if messages were modified, else False.
        """
        if not isinstance(prompt_budget, int) or prompt_budget <= 0:
            return False

        normalized_messages = list(messages) if messages_already_projected else self._normalize_active_compaction_boundary(messages)
        boundary_trimmed = normalized_messages != messages
        if boundary_trimmed:
            messages.clear()
            messages.extend(normalized_messages)

        footprint = (processor_config or {}).get("_request_token_footprint") or {}
        provider = footprint.get("provider")
        token_counter = (self.ensure_prompt_token_counter(model_name, provider=provider)
                         if provider is not None else self.ensure_prompt_token_counter(model_name))
        tool_tokens = int(footprint.get("tool_definition_tokens", 0))
        if tool_tokens >= prompt_budget:
            raise ValueError("Bound tool definitions exhaust the prompt budget; history trimming cannot repair this request")
        # Tools are immutable request overhead, never repeated per history block.
        prompt_budget -= tool_tokens
        token_cache = self.get_token_cache()

        total_tokens = token_cache.count_messages_tokens(messages, token_counter)
        usage_percent = (total_tokens / prompt_budget * 100) if prompt_budget > 0 else 0
        reason_suffix = f" ({reason})" if reason else ""

        if total_tokens <= prompt_budget:
            self._close_over_budget_episode(
                processor_name=processor_name,
                reason=reason,
                prompt_budget=prompt_budget,
            )
            if log_within_budget:
                logger.info(
                    "📊 [TOKEN] %s: %s/%s tokens (%.1f%%) ✅ Within budget%s",
                    processor_name,
                    total_tokens,
                    prompt_budget,
                    usage_percent,
                    reason_suffix,
                )
            return boundary_trimmed

        should_warn, suppressed_count = self._should_log_prompt_over_budget_warning(
            processor_name=processor_name,
            reason=reason,
            prompt_budget=prompt_budget,
        )
        if should_warn:
            suppressed_suffix = (
                f" Suppressed duplicate warnings since last emission: {suppressed_count}."
                if suppressed_count
                else ""
            )
            first_episode_emission = self._is_first_over_budget_emission(
                processor_name=processor_name,
                reason=reason,
                prompt_budget=prompt_budget,
            )
            if first_episode_emission:
                self._log_top_token_contributors(
                    messages=messages,
                    token_cache=token_cache,
                    token_counter=token_counter,
                    processor_name=processor_name,
                    total_tokens=total_tokens,
                    prompt_budget=prompt_budget,
                    usage_percent=usage_percent,
                    reason=reason,
                    suppressed_count=suppressed_count,
                )
                logger.warning(
                    "⚠️ [TOKEN] %s: %s/%s tokens (%.1f%%) ❌ EXCEEDS budget – trimming history...%s%s",
                    processor_name,
                    total_tokens,
                    prompt_budget,
                    usage_percent,
                    reason_suffix,
                    suppressed_suffix,
                )
            else:
                # Ongoing overflow episode: the per-call reprojection keeps the
                # raw prompt over budget by design; a repeated WARNING with a
                # full contributor dump reads as thrashing when it is steady
                # state. Keep a compact INFO heartbeat instead.
                logger.info(
                    "📊 [TOKEN] %s: %s/%s tokens (%.1f%%) over budget pre-trim (steady-state reprojection)%s%s",
                    processor_name,
                    total_tokens,
                    prompt_budget,
                    usage_percent,
                    reason_suffix,
                    suppressed_suffix,
                )

        preserved_messages, history_messages = self._extract_preserved_and_history(messages)
        if not messages:
            return False

        preserved_tokens = token_cache.count_messages_tokens(preserved_messages, token_counter)
        remaining_budget = prompt_budget - preserved_tokens

        if remaining_budget < 0:
            can_drop_system = allow_drop_system and (
                len(preserved_messages) >= 2
                and getattr(preserved_messages[0], "role", None) == "system"
                and getattr(preserved_messages[-1], "role", None) == "user"
            )
            if can_drop_system:
                user_only_tokens = token_cache.count_messages_tokens([preserved_messages[-1]], token_counter)
                if user_only_tokens <= prompt_budget:
                    logger.warning(
                        "[TokenBudgetManager] %s dropping system prompt for recovery (%s/%s tokens).",
                        processor_name,
                        user_only_tokens,
                        prompt_budget,
                    )
                    original_len = len(messages)
                    messages.clear()
                    messages.append(preserved_messages[-1])
                    return len(messages) != original_len

            logger.warning(
                "[TokenBudgetManager] %s prompt (system + user input) exceeds budget (%s/%s tokens). History will be empty.",
                processor_name,
                preserved_tokens,
                prompt_budget,
            )
            original_len = len(messages)
            messages.clear()
            messages.extend(preserved_messages)
            return len(messages) != original_len

        final_history, _ = self._trim_history_messages(
            history_messages=history_messages,
            remaining_budget=remaining_budget,
            token_cache=token_cache,
            token_counter=token_counter,
            trim_strategies=resolve_history_trim_strategies(processor_config),
            processor_name=processor_name,
            processor_config=processor_config,
            fold_registry=getattr(self, "_fold_registry", None),
        )
        final_messages = self._build_final_messages(preserved_messages, final_history)

        final_total_tokens = token_cache.count_messages_tokens(final_messages, token_counter)
        trimmed_count = len(messages) - len(final_messages)
        token_reduction = max(total_tokens - final_total_tokens, 0)

        # 강제 복구 경로(force trim)에서 system 때문에 최신 user가 소실되면,
        # system을 드랍하고 user를 살려 턴 의도를 유지한다.
        if allow_drop_system and not self._contains_user_message(final_messages):
            recovered_user_history, _recovered_tokens = self._recover_latest_user_message_within_budget(
                history_messages=history_messages,
                remaining_budget=prompt_budget,
                token_cache=token_cache,
                token_counter=token_counter,
            )
            if recovered_user_history:
                logger.warning(
                    "[TokenBudgetManager] %s dropping system prompt to preserve latest user turn.",
                    processor_name,
                )
                original_len = len(messages)
                messages.clear()
                messages.extend(recovered_user_history)
                return len(messages) != original_len

        if trimmed_count > 0 or token_reduction > 0:
            final_usage_percent = (final_total_tokens / prompt_budget * 100) if prompt_budget > 0 else 0
            logger.info(
                "[TokenBudgetManager] Trimmed %s message(s); prompt tokens now %s (budget %s, reduced %s)",
                trimmed_count,
                final_total_tokens,
                prompt_budget,
                token_reduction,
            )
            logger.info(
                "📊 [TOKEN] %s: %s/%s tokens (%.1f%%) ✅ Within budget (post-trim)%s",
                processor_name,
                final_total_tokens,
                prompt_budget,
                final_usage_percent,
                reason_suffix,
            )
            messages.clear()
            messages.extend(final_messages)
            return True

        if final_total_tokens > prompt_budget:
            can_drop_system = allow_drop_system and (
                len(final_messages) >= 2
                and getattr(final_messages[0], "role", None) == "system"
                and getattr(final_messages[-1], "role", None) == "user"
            )
            if can_drop_system:
                user_only_tokens = token_cache.count_messages_tokens([final_messages[-1]], token_counter)
                if user_only_tokens <= prompt_budget:
                    logger.warning(
                        "[TokenBudgetManager] %s dropping system prompt after trim for recovery (%s/%s tokens).",
                        processor_name,
                        user_only_tokens,
                        prompt_budget,
                    )
                    original_len = len(messages)
                    messages.clear()
                    messages.append(final_messages[-1])
                    return len(messages) != original_len

            logger.warning(
                "[TokenBudgetManager] Unable to trim below budget with current preserve rules (%s/%s tokens)",
                final_total_tokens,
                prompt_budget,
            )
            final_usage_percent = (final_total_tokens / prompt_budget * 100) if prompt_budget > 0 else 0
            logger.warning(
                "⚠️ [TOKEN] %s: %s/%s tokens (%.1f%%) ❌ Still exceeds budget after trim%s",
                processor_name,
                final_total_tokens,
                prompt_budget,
                final_usage_percent,
                reason_suffix,
            )
        return False

    def force_trim_to_prompt_budget(
        self,
        messages: list["Message"],
        model_name: str,
        processor_name: str,
        prompt_budget: int,
        *,
        processor_config: dict[str, Any] | None = None,
        reason: str | None = None,
        messages_already_projected: bool = False,
        provider: str | None = None,
        tools_payload: Any = None,
    ) -> bool:
        """Configured budget와 무관하게 지정 budget으로 즉시 트림."""
        if provider is not None or tools_payload is not None:
            processor_config = dict(processor_config or {})
            counter = PromptTokenCounter(model=model_name, provider=provider)
            processor_config["_request_token_footprint"] = {
                "provider": provider, "tool_definition_tokens": counter.count_tool_definition_tokens(tools_payload),
            }
        return self._trim_messages_to_prompt_budget(
            messages=messages,
            model_name=model_name,
            processor_name=processor_name,
            prompt_budget=prompt_budget,
            processor_config=processor_config,
            log_within_budget=False,
            reason=reason,
            allow_drop_system=True,
            messages_already_projected=messages_already_projected,
        )

    def enforce_input_token_budget(
        self,
        messages: list["Message"],
        model_name: str,
        processor_name: str,
        processor_config: dict[str, Any],
        *,
        messages_already_projected: bool = False,
    ) -> None:
        """Trim historical messages so the prompt fits within the configured budget."""
        input_limit = self.resolve_input_token_limit(processor_config)
        if not input_limit:
            return

        reserve = self.resolve_output_reserve(processor_config) or 0
        prompt_budget = self.resolve_prompt_budget(
            processor_config,
            input_limit=input_limit,
            reserve=reserve,
        )
        if not prompt_budget:
            return
        self._trim_messages_to_prompt_budget(
            messages=messages,
            model_name=model_name,
            processor_name=processor_name,
            prompt_budget=prompt_budget,
            processor_config=processor_config,
            log_within_budget=True,
            allow_drop_system=False,
            messages_already_projected=messages_already_projected,
        )
