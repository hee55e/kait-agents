"""Runtime state and ID normalization helpers for tool execution."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.core.common.tool_turn_repair import (
    resolve_tool_call_id,
    resolve_tool_call_name,
)
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)


def _segments_signature(value: Any) -> str | None:
    """세그먼트 변경 감지를 위한 안정적 시그니처를 계산한다."""
    if value is None:
        return None
    try:
        return safe_json_dumps(value, sort_keys=True, ensure_ascii=False)
    except Exception:
        try:
            return safe_json_dumps(
                {"__unserializable_type__": type(value).__name__},
                sort_keys=True,
                ensure_ascii=False,
            )
        except Exception:
            return '{"__unserializable_type__":"unknown"}'


@dataclass
class ToolExecutionRuntime:
    """process_tool_execution_events 실행 중 공유되는 mutable runtime 컨텍스트."""

    recursion_state: Any
    processor: Any
    step: int
    iteration: int
    current_group_id: str
    streaming_enabled: bool
    segment_recorder: Any | None
    tool_logs: list[dict[str, Any]]
    messages: list[Message]
    provider: str
    tool_results_batch: list[dict[str, Any]] = field(default_factory=list)
    pending_input_injections: list[dict[str, Any]] = field(default_factory=list)
    segment_updated_this_iteration: bool = False
    processed_tool_call_ids: set[str] = field(default_factory=set)
    initial_segments_signature: str | None = None

    def mark_segment_updated(self) -> None:
        self.segment_updated_this_iteration = True

    def __post_init__(self) -> None:
        segments = None
        if self.segment_recorder and hasattr(self.segment_recorder, "cognitive_segments"):
            segments = self.segment_recorder.cognitive_segments
        self.initial_segments_signature = _segments_signature(segments)

    def has_segments_changed(self) -> bool:
        segments = None
        if self.segment_recorder and hasattr(self.segment_recorder, "cognitive_segments"):
            segments = self.segment_recorder.cognitive_segments
        return _segments_signature(segments) != self.initial_segments_signature


@dataclass
class ToolIdNormalizationContext:
    """도구 결과 ID 정규화 상태."""

    requested_ids: set[str] = field(default_factory=set)
    id_map_by_name: dict[str, list[str]] = field(default_factory=dict)
    name_by_id: dict[str, str] = field(default_factory=dict)


def build_id_normalization_context(
    original_tool_calls: list[dict[str, Any]] | None,
) -> ToolIdNormalizationContext:
    """원본 tool_call 목록으로 ID 정규화 인덱스를 생성합니다."""
    context = ToolIdNormalizationContext()

    if not original_tool_calls:
        return context

    for index, tool_call in enumerate(original_tool_calls):
        if not isinstance(tool_call, dict):
            continue
        name = resolve_tool_call_name(tool_call)
        tool_call_id = resolve_tool_call_id(tool_call, fallback_index=index)
        if not name or not tool_call_id:
            continue

        context.requested_ids.add(tool_call_id)
        context.id_map_by_name.setdefault(name, []).append(tool_call_id)
        context.name_by_id[tool_call_id] = name

    return context


def normalize_tool_event_identity(
    event_data: dict[str, Any],
    normalization_context: ToolIdNormalizationContext,
) -> tuple[str | None, str]:
    """Normalize provider/event tool IDs without attributing foreign results.

    Any explicit provider/event ID alias is authority-bearing, resolved in the
    precedence order ``tool_call_id`` → ``tool_use_id`` → ``id``. If original
    assistant tool calls are known and the resolved event ID is not one of them,
    the result is rejected so it cannot be attached to an unrelated pending tool
    turn. Missing IDs may still be backfilled when KAIT can map them to an original
    call; otherwise a synthetic ID is minted for legacy/unanchored direct-tool flows.
    """
    raw_id = (
        event_data.get("tool_call_id")
        or event_data.get("tool_use_id")
        or event_data.get("id")
    )
    tool_call_id = str(raw_id or "").strip()
    tool_name = str(event_data.get("tool_name") or event_data.get("name") or "unknown").strip() or "unknown"

    def _remove_mapped_id(mapped_id: str) -> None:
        expected_name = normalization_context.name_by_id.get(mapped_id)
        if expected_name:
            ids = normalization_context.id_map_by_name.get(expected_name)
            if ids:
                while mapped_id in ids:
                    ids.remove(mapped_id)
            return

        # Defensive fallback for malformed legacy contexts. Normal contexts are
        # keyed by id->name above; scanning every tool-name bucket on every
        # result makes large parallel tool batches O(n²).
        for ids in normalization_context.id_map_by_name.values():
            if mapped_id in ids:
                ids.remove(mapped_id)
                return

    def _pop_expected_id_for_name() -> str | None:
        potential_ids = normalization_context.id_map_by_name.get(tool_name, [])
        if potential_ids:
            return potential_ids.pop(0)
        for ids in normalization_context.id_map_by_name.values():
            if ids:
                return ids.pop(0)
        if normalization_context.requested_ids:
            return sorted(normalization_context.requested_ids)[0]
        return None

    if tool_call_id:
        if tool_call_id in normalization_context.requested_ids:
            expected_name = normalization_context.name_by_id.get(tool_call_id)
            if expected_name and tool_name != "unknown" and tool_name != expected_name:
                event_data["foreign_tool_call_id"] = tool_call_id
                event_data["expected_tool_name"] = expected_name
                event_data["tool_call_id_mismatch_rejected"] = True
                event_data["tool_call_id_recovery_source"] = "tool_call_id_name_mismatch_rejected"
                event_data.pop("tool_call_id", None)
                logger.error(
                    "[ToolExec] Rejected tool result name mismatch: id=%s expected_tool=%s actual_tool=%s",
                    mask_identifier(tool_call_id),
                    expected_name,
                    tool_name,
                )
                return None, tool_name
            event_data["tool_call_id"] = tool_call_id
            _remove_mapped_id(tool_call_id)
            return tool_call_id, tool_name
        if not normalization_context.requested_ids:
            event_data["tool_call_id"] = tool_call_id
            return tool_call_id, tool_name

        event_data["foreign_tool_call_id"] = tool_call_id
        event_data["tool_call_id_mismatch_rejected"] = True
        event_data["tool_call_id_recovery_source"] = "foreign_tool_call_id_rejected"
        event_data.pop("tool_call_id", None)
        logger.error(
            "[ToolExec] Rejected foreign tool_call_id: tool=%s actual=%s requested=%s",
            tool_name,
            mask_identifier(tool_call_id),
            [mask_identifier(item) for item in sorted(normalization_context.requested_ids)],
        )
        return None, tool_name

    expected_id = _pop_expected_id_for_name()
    if expected_id:
        event_data["tool_call_id_recovered"] = True
        event_data["tool_call_id_recovery_source"] = "original_tool_calls_name_or_batch_match"
        logger.warning(
            "[ToolExec] Missing tool_call_id backfilled: %s for '%s'",
            mask_identifier(expected_id),
            tool_name,
        )
        tool_call_id = expected_id
        event_data["tool_call_id"] = expected_id
        return tool_call_id, tool_name

    if not tool_call_id:
        try:
            digest_source = safe_json_dumps(event_data, sort_keys=True, ensure_ascii=False)
        except Exception:
            digest_source = str(event_data)
        digest = hashlib.sha1(
            digest_source.encode("utf-8", errors="replace"), usedforsecurity=False
        ).hexdigest()[:12]
        tool_call_id = f"synthetic_tool_result_{tool_name}_{digest}"
        event_data["tool_call_id"] = tool_call_id
        event_data["tool_call_id_recovered"] = True
        event_data["tool_call_id_recovery_source"] = "synthetic_missing_tool_call_id"
        logger.warning(
            "[ToolExec] Missing tool_call_id repaired with synthetic id: tool=%s id=%s",
            tool_name,
            mask_identifier(tool_call_id),
        )

    return tool_call_id, tool_name


__all__ = [
    "ToolExecutionRuntime",
    "ToolIdNormalizationContext",
    "build_id_normalization_context",
    "normalize_tool_event_identity",
]
