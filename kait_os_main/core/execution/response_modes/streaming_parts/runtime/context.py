"""Context and non-stream chunk recording helpers for StreamingHandler."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.common.tool_activity import get_tool_result
from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_RESULT

from ..core.constants import (
    _SEGMENT_CONTENT,
    _SEGMENT_NATIVE_TOOL_CALL,
    _SEGMENT_PERCEPTION_LOG,
    _SEGMENT_VISUAL_BLOCK,
    _SSE_TOOL_CALL,
)

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")


class StreamingContextMixin:
    def _next_item_seq(self) -> int:
        """Allocate the per-turn item sequence (1-based, monotonic).

        This is the single ordering identity shared by the live SSE stream and
        the persisted history serializations: every appended cognitive segment
        gets one, so both paths sort identically without frontend heuristics.
        The counter survives mid-turn segment resets on purpose — uniqueness
        within the turn matters more than density.
        """
        current = getattr(self, "_turn_item_seq", 0) + 1
        self._turn_item_seq = current
        return current

    def _append_cognitive_segment(self, segment: dict[str, Any]) -> dict[str, Any]:
        """Single append choke point: stamps `seq` then appends in emission order."""
        segment.setdefault("seq", self._next_item_seq())
        self.cognitive_segments.append(segment)
        return segment


    def rollback_cognitive_segments(self, segment_start_index: int) -> bool:
        """Discard a bounded suffix without reusing sequence identities.

        Only an exact in-range integer boundary is accepted. Tool-segment aliases
        survive only when they still reference a retained segment object.
        """
        segments = self.cognitive_segments
        if type(segment_start_index) is not int or not isinstance(segments, list):
            return False
        if segment_start_index < 0 or segment_start_index > len(segments):
            return False

        retained_segments = segments[:segment_start_index]
        retained_segment_ids = {id(segment) for segment in retained_segments}
        tool_segment_index = self._tool_segment_index

        self.cognitive_segments = retained_segments
        self._tool_segment_index = (
            {
                key: segment
                for key, segment in tool_segment_index.items()
                if id(segment) in retained_segment_ids
            }
            if isinstance(tool_segment_index, dict)
            else {}
        )
        return True

    def clear_cognitive_segments_preserving_sequence(self) -> bool:
        """Fail-closed full clear that preserves the per-turn sequence high-water."""

        sequence_high_water = getattr(self, "_turn_item_seq", None)
        try:
            self.cognitive_segments = []
            self._tool_segment_index = {}
        except Exception:
            return False
        return bool(
            isinstance(self.cognitive_segments, list)
            and not self.cognitive_segments
            and isinstance(self._tool_segment_index, dict)
            and not self._tool_segment_index
            and getattr(self, "_turn_item_seq", None) == sequence_high_water
        )

    def reset_for_new_turn(self):
        """Full reset for a new user turn."""
        logger.info(
            "[StreamingHandler] 🆕 Full reset for new user turn (clearing %d segments)",
            len(self.cognitive_segments),
        )
        self.cognitive_segments = []
        self.response_metadata = {}
        self._tool_segment_index = {}
        self._turn_item_seq = 0
        self.segment_context = {"group_id": None, "node_id": None}

    def start_new_assistant_boundary(self) -> None:
        """Reset live assistant progress for a synthetic boundary while preserving segment scope."""
        segment_context = self.segment_context if isinstance(self.segment_context, dict) else {}
        preserved_group_id = segment_context.get("group_id")
        preserved_node_id = segment_context.get("node_id")
        logger.info(
            "[StreamingHandler] ↕️ New assistant boundary after compaction (clearing %d segments, group_id=%s, node_id=%s)",
            len(self.cognitive_segments),
            preserved_group_id,
            preserved_node_id,
        )
        self.cognitive_segments = []
        self.response_metadata = {}
        self._tool_segment_index = {}
        self._turn_item_seq = 0
        self.segment_context = {
            "group_id": preserved_group_id,
            "node_id": preserved_node_id,
        }

    def set_segment_context(self, *, group_id: str | None = None, node_id: str | None = None) -> None:
        """병렬 그룹 컨텍스트를 설정 (DB 저장용)."""
        self.segment_context = {"group_id": group_id, "node_id": node_id}

    def _apply_segment_context(self, segments: list[dict[str, Any]]) -> None:
        """세그먼트에 실제 병렬 슬롯 메타데이터를 주입."""
        group_id = self.segment_context.get("group_id")
        node_id = self.segment_context.get("node_id")
        if not group_id or not node_id:
            return

        for segment in segments:
            if "group_id" not in segment:
                segment["group_id"] = group_id
            if "node_id" not in segment:
                segment["node_id"] = node_id

    def _attach_parallel_context(self, payload: dict[str, Any]) -> dict[str, Any]:
        """SSE payload에 실제 병렬 슬롯 컨텍스트(group_id/node_id)를 주입."""
        if not isinstance(payload, dict):
            return payload

        group_id = self.segment_context.get("group_id")
        node_id = self.segment_context.get("node_id")
        if not group_id or not node_id:
            return payload
        if "group_id" not in payload:
            payload["group_id"] = group_id
        if "node_id" not in payload:
            payload["node_id"] = node_id
        return payload

    def inject_initial_segments(self, pipeline_state: dict[str, Any] | None = None):
        """pipeline_state.initial_segments를 cognitive_segments에 추가."""
        if not pipeline_state:
            return

        initial_segments = pipeline_state.get("initial_segments", [])
        if not initial_segments:
            return

        for segment in initial_segments:
            if segment.get("type") == _SEGMENT_PERCEPTION_LOG:
                existing = [s for s in self.cognitive_segments if s.get("type") == _SEGMENT_PERCEPTION_LOG]
                if existing:
                    logger.debug("[StreamingHandler] perception_log already exists, skipping duplicate")
                    continue

            self._append_cognitive_segment(segment)
            logger.info("[StreamingHandler] ✨ Injected initial segment: type=%s", segment.get("type"))

        logger.info("[StreamingHandler] Injected %d initial segments", len(initial_segments))

    def configure_capture(self, config: dict[str, bool] | None = None):
        """Update which segment types should be persisted."""
        logger.info("[StreamingHandler] configure_capture called with: %s", config)
        logger.info("[StreamingHandler] Current capture_config: %s", self.capture_config)

        if not config:
            logger.info("[StreamingHandler] No config provided, keeping defaults")
            return

        merged = {**self.capture_config}
        for key, value in config.items():
            if key in merged and value is not None:
                merged[key] = bool(value)
        self.capture_config = merged
        logger.info("[StreamingHandler] Updated capture_config: %s", self.capture_config)

    def _reset_segments(self):
        """Reset segments for a new LLM response while preserving visual blocks."""
        preserved_visual_blocks = [
            seg for seg in self.cognitive_segments if normalize_segment_type(seg.get("type")) == _SEGMENT_VISUAL_BLOCK
        ]

        logger.info(
            "[StreamingHandler] 🔄 Resetting segments (was %d segments, preserving %d visual_block segments)",
            len(self.cognitive_segments),
            len(preserved_visual_blocks),
        )

        self.cognitive_segments = preserved_visual_blocks
        self.response_metadata = {}
        self._tool_segment_index = {}

    def _should_capture(self, segment_type: str) -> bool:
        return self.capture_config.get(segment_type, True)

    def _close_active_content_segment(self, segment: dict[str, Any] | None) -> None:
        """도구 경계에서 열린 content 세그먼트를 닫아 순서를 보존."""
        if segment and not segment.get("isClosed"):
            segment["isClosed"] = True

    def _find_open_native_tool_call_id(self, tool_name: str | None) -> str | None:
        """tool_result에 id가 없을 때 최근 native_tool_call 세그먼트를 역추적."""
        for seg in reversed(self.cognitive_segments):
            if (
                normalize_segment_type(seg.get("type")) == _SEGMENT_NATIVE_TOOL_CALL
                and seg.get("tool_name") == tool_name
                and seg.get("completed") is not True
            ):
                return seg.get("tool_call_id")
        return None

    def record_tool_event_from_execution(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        processor_name: str | None,
        step: int,
        iteration: int | None = None,
        group_id: str | None = None,
    ):
        """Called from RecursionMixin for tool_call/tool_result/tool_error events."""
        tool_call_id = payload.get("tool_call_id") or payload.get("tool_use_id") or payload.get("id")
        tool_name = payload.get("tool_name") or payload.get("name")

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "[SegmentRecorder] record_tool_event: event=%s, tool_call_id=%s, iteration=%s, "
                "tool_name=%s, current_index_keys=%s, segments_count=%s",
                event,
                tool_call_id,
                iteration,
                tool_name,
                list(self._tool_segment_index.keys()),
                len(self.cognitive_segments),
            )

        if event == _SSE_TOOL_CALL:
            self._record_tool_call_segment(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tool_args=payload.get("tool_args") if "tool_args" in payload else payload.get("args"),
                provider=payload.get("provider"),
                step=payload.get("step", step),
                processor_name=processor_name,
                iteration=iteration,
                group_id=group_id,
            )
            return

        if event in (TOOL_EVENT_RESULT, TOOL_EVENT_ERROR):
            result_payload = get_tool_result(payload if isinstance(payload, dict) else {})
            error_message = payload.get("error")
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "[SegmentRecorder] Updating tool segment: tool_call_id=%s, iteration=%s, "
                    "has_result=%s, result_preview=%s",
                    tool_call_id,
                    iteration,
                    bool(result_payload),
                    str(result_payload)[:100],
                )

            self._update_tool_segment(
                tool_call_id=tool_call_id,
                result=result_payload,
                error=error_message,
                raw_event=payload,
                iteration=iteration,
                group_id=group_id,
            )

    def record_visual_block(
        self,
        visual_block: dict[str, Any],
        *,
        processor_name: str | None = None,
        step: int = 0,
        iteration: int | None = None,
        group_id: str | None = None,
        node_id: str | None = None,
    ):
        """Record a visual_block segment from structured output or tool execution."""
        component = visual_block.get("component", "unknown")
        logger.info(
            "🎨 [SegmentRecorder] Recording visual_block: component=%s, step=%s, iteration=%s, group_id=%s",
            component,
            step,
            iteration,
            group_id,
        )

        if group_id is None:
            group_id = self.segment_context.get("group_id")
        if node_id is None:
            node_id = self.segment_context.get("node_id")

        segment = {
            "type": _SEGMENT_VISUAL_BLOCK,
            "component": component,
            "component_version": visual_block.get("component_version", "1.0"),
            "schema_version": visual_block.get("schema_version", "1.0"),
            "title": visual_block.get("title"),
            "data": visual_block.get("data"),
            "data_ref": visual_block.get("data_ref"),
            "persist": visual_block.get("persist", True),
            "stream": visual_block.get("stream", True),
            "interactive": visual_block.get("interactive", True),
            "timestamp": utc_now_iso(),
            "step": step,
            "processor_name": processor_name,
            "iteration": iteration,
            "group_id": group_id,
            "node_id": node_id,
        }
        segment = {k: v for k, v in segment.items() if v is not None}
        self._append_cognitive_segment(segment)

        logger.info(
            "✅ [SegmentRecorder] Added visual_block segment: component=%s, segments_count=%d",
            component,
            len(self.cognitive_segments),
        )

    def record_content(
        self,
        content: str,
        *,
        processor_name: str | None = None,
        step: int = 0,
        iteration: int | None = None,
        group_id: str | None = None,
        node_id: str | None = None,
    ):
        """Record a content segment from structured output mode."""
        if not self._should_capture(_SEGMENT_CONTENT) or not content:
            return

        if group_id is None:
            group_id = self.segment_context.get("group_id")
        if node_id is None:
            node_id = self.segment_context.get("node_id")

        segment = {
            "type": _SEGMENT_CONTENT,
            "text": content,
            "timestamp": utc_now_iso(),
            "step": step,
            "processor_name": processor_name,
            "iteration": iteration,
            "group_id": group_id,
            "node_id": node_id,
            "isClosed": True,
        }
        segment = {k: v for k, v in segment.items() if v is not None}
        self._append_cognitive_segment(segment)

        logger.info(
            "📝 [SegmentRecorder] Added content segment: len=%d, segments_count=%d",
            len(content),
            len(self.cognitive_segments),
        )
