# 파일명: services/conversation/stream_handler.py
"""
스트리밍 처리 서비스
- SSE 이벤트 처리
- 응답 스트림 관리
- 이벤트 파싱 및 변환
"""

import json
import logging
import time
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_KEY,
    COGNITIVE_SEGMENTS_LOG_KEY,
    append_cognitive_segments_snapshot,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
    materialize_stream_content_from_metadata,
    materialize_stream_text_from_cognitive_segments,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import (
    UniversalContent,
    ensure_ucf,
    extract_text,
    has_visible_content,
)
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.events import extract_event_payload
from kait_os_main.core.common.fallback_ladder_observability import record_fallback_ladder_hit
from kait_os_main.core.common.interrupted_policy import (
    derive_interrupted_reason_from_stream_error,
    resolve_interrupted_reason_policy,
)
from kait_os_main.core.common.metadata_persistence import dedupe_transcript_authoritative_metadata
from kait_os_main.core.common.persistable_processors import (
    resolve_persistable_processors,
    set_persistable_processors,
)
from kait_os_main.core.common.terminal_finality import (
    POST_TOOL_FINAL_MISSING_DIAGNOSTIC,
    PROVIDER_RESPONSE_NON_TERMINAL_REASON,
    PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON,
    is_graph_authorized_worker_wait_silent_close_event,
    is_progress_only_tool_activity_segment,
    is_resolved_tool_activity_segment,
    provider_response_blocked_reason,
    provider_response_partial_terminal_reason,
    renderable_segment_to_ucf_part,
    stream_error_reason_for_terminal_block,
    terminal_blocked_reason_from_diagnostics,
)
from kait_os_main.core.common.terminal_finality import (
    provider_response_terminal as is_provider_response_terminal,
)
from kait_os_main.core.runtime.service_ports import normalize_canonical_turn_transcript
from kait_os_main.services.conversation.flow import (
    collect_unresolved_tool_turn_ids,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(__name__)

STREAM_HANDLER_CONTROL_KEY = "_stream_handler_control"
STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH = "drop_passthrough"
STREAM_HANDLER_REASON_DUPLICATE_TERMINAL = "duplicate_terminal"
_MAX_COGNITIVE_SEGMENTS_LOG_ENTRIES = 48
_FALLBACK_TEXT_STREAM_EVENT_TYPES = frozenset({"intermediate_token", "content", "content_chunk"})
_SNAPSHOT_TEXT_STREAM_EVENT_TYPES = frozenset({"content", "content_chunk"})
_LIVE_MEDIA_EVENT_FIELDS = {
    SegmentType.IMAGE_GENERATION.value: "image",
    SegmentType.AUDIO_GENERATION.value: "audio",
    SegmentType.VIDEO_GENERATION.value: "video",
    SegmentType.VISUAL_BLOCK.value: "visual_block",
}
_LIVE_TOOL_EVENT_TYPES = frozenset(
    {
        "tool_call_start",
        "tool_call_partial",
        "tool_call",
        "tool_result",
        "tool_error",
        "native_tool_call",
        "native_tool_update",
        "native_tool_result",
    }
)
_LIVE_TOOL_PROGRESS_ONLY_EVENT_TYPES = frozenset({"tool_call_partial", "native_tool_update"})
_LIVE_TOOL_COMMITTED_CALL_EVENT_TYPES = frozenset({"tool_call", "native_tool_call"})
_INTERRUPTED_GENERIC_REASONS = frozenset({"", "unknown", "interrupted"})
_INTERRUPTED_CANONICAL_ROOT_KEYS = (
    "reason_category",
    "reason_policy",
    "should_persist_interrupted",
    "title",
    "interrupted_badge",
    "interrupted_message",
    "interrupted_severity",
    "interrupted_user_action",
    "ux_state",
    "ux_severity",
    "user_action",
    "openai_response_id",
    "response_status",
    "incomplete_details",
    "retry_provenance",
    "request_id",
    "message",
    "error_message",
    "error_info",
    "status",
    "execution_id",
    "turn_id",
)
_INTERRUPTED_DIAGNOSTIC_KEYS = (
    "openai_response_id",
    "response_status",
    "incomplete_details",
    "retry_provenance",
    "request_id",
)
_MISSING_INTERRUPTED_DIAGNOSTIC_VALUES = (None, "", [])
_BACKGROUND_HANDOFF_STATUSES = frozenset({"running", "submitted", "queued", "pending", "background"})
_STREAM_ERROR_PARTIAL_OUTPUT_INLINE_TEXT_LIMIT = 12000

class StreamHandler:
    """스트리밍 이벤트 처리 전담"""

    def __init__(self):
        self._ui_response_stream_cache = ""
        self._ui_response_stream_parts: list[str] = []
        self.live_stream_char_count = 0
        self.live_stream_utf8_byte_count = 0
        self.ui_response_stream = ""
        self.materialized_ui_response_stream_len = 0
        self.full_ai_response: UniversalContent = ""
        self.metadata: dict[str, Any] = {}
        self.collected_attachments = []
        # ✅ cognitiveSegments 최신 스냅샷 (중단 저장용)
        self.last_cognitive_segments: list[dict[str, Any]] | None = None
        # ✅ cognitive_segments_update append-only 로그 (DB 영속화용 SSOT)
        self.cognitive_segments_log: list[dict[str, Any]] = []
        # ✅ 스트리밍 토큰 수신 여부 (final_chunk 중복 방지)
        self.has_stream_tokens: bool = False
        # llm_token(primary) 수신 여부. fallback(content/content_chunk)은 primary가 없을 때만 누적.
        self.has_primary_stream_tokens: bool = False
        # ✅ Parallel Streaming Support
        self.parallel_streams: dict[str, str] = {}  # node_id -> text
        self.primary_stream_node: str | None = None  # First detected node for main UI stream
        self.last_terminal_event_name: str | None = None
        self.last_terminal_event_monotonic: float | None = None
        self.live_tool_activity_observed: bool = False
        self.live_tool_event_count: int = 0
        self.live_tool_call_ids: set[str] = set()
        self.last_tool_event_stream_len: int = 0
        self._last_terminal_final_response_source: str = "empty"
        self._last_terminal_final_response_rung: str = "empty"

    @property
    def ui_response_stream(self) -> str:
        """Materialized live assistant text.

        Token streams append many small chunks.  Keeping pending chunks in a list
        avoids repeated whole-string copies on the hot token path while preserving
        the public attribute contract for callers that read or assign the field.
        """
        if self._ui_response_stream_parts:
            self._ui_response_stream_cache += "".join(self._ui_response_stream_parts)
            self._ui_response_stream_parts = []
        return self._ui_response_stream_cache

    @ui_response_stream.setter
    def ui_response_stream(self, value: Any) -> None:
        if isinstance(value, str):
            text = value
        elif value in (None, "", []):
            text = ""
        else:
            text = str(value)
        self._ui_response_stream_cache = text
        self._ui_response_stream_parts = []
        self.live_stream_char_count = len(text)
        self.live_stream_utf8_byte_count = len(text.encode("utf-8"))

    def _append_ui_response_stream(self, text: str) -> None:
        if text:
            self._ui_response_stream_parts.append(text)
            self.live_stream_char_count += len(text)
            self.live_stream_utf8_byte_count += len(text.encode("utf-8"))

    @staticmethod
    def _is_session_compaction_segment(segment: Any) -> bool:
        if not isinstance(segment, dict):
            return False
        return str(segment.get("type") or "").strip().lower() == "session_compaction"

    @classmethod
    def _prune_session_compaction_segments(cls, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(segments, list) or not segments:
            return []

        session_indexes: list[int] = []
        latest_processing_by_mode: dict[str, int] = {}
        latest_completed_by_mode: dict[str, int] = {}
        for idx, segment in enumerate(segments):
            if not cls._is_session_compaction_segment(segment):
                continue
            session_indexes.append(idx)
            mode = str(segment.get("mode") or "auto").strip().lower() or "auto"
            status = str(segment.get("status") or "").strip().lower()
            phase = str(segment.get("phase") or "").strip().lower()
            is_processing = status in {"processing", "running", "in_progress"} or phase == "summarizing"
            if is_processing:
                latest_processing_by_mode[mode] = idx
            else:
                latest_completed_by_mode[mode] = idx

        if not session_indexes:
            return segments

        keep_indexes = set(latest_processing_by_mode.values()) | set(latest_completed_by_mode.values())
        if len(keep_indexes) >= len(session_indexes):
            return segments

        return [
            segment
            for idx, segment in enumerate(segments)
            if idx not in session_indexes or idx in keep_indexes
        ]

    @staticmethod
    def _trim_cognitive_segments_log(log_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(log_entries) <= _MAX_COGNITIVE_SEGMENTS_LOG_ENTRIES:
            return log_entries
        trimmed = log_entries[-_MAX_COGNITIVE_SEGMENTS_LOG_ENTRIES:]
        for idx, entry in enumerate(trimmed, start=1):
            if isinstance(entry, dict):
                entry["seq"] = idx
        return trimmed

    def reset(self):
        """스트림 상태 초기화"""
        self.ui_response_stream = ""
        self.materialized_ui_response_stream_len = 0
        self.full_ai_response = ""
        self.metadata = {}
        self.collected_attachments = []
        self.last_cognitive_segments = None
        self.cognitive_segments_log = []
        self.has_stream_tokens = False
        self.has_primary_stream_tokens = False
        self.parallel_streams = {}
        self.primary_stream_node = None
        self.last_terminal_event_name = None
        self.last_terminal_event_monotonic = None
        self.live_tool_activity_observed = False
        self.live_tool_event_count = 0
        self.live_tool_call_ids = set()
        self.last_tool_event_stream_len = 0
        self._last_terminal_final_response_source = "empty"
        self._last_terminal_final_response_rung = "empty"

    def start_new_assistant_boundary(self) -> None:
        """
        Split the current live assistant projection into a new persisted/render boundary.

        Used when the runtime emits a synthetic user-turn boundary such as
        `session_compaction_summary`. The pre-boundary assistant progress must stay
        persisted as its own message, while subsequent streaming should start from a
        clean accumulator instead of mutating the same assistant row.
        """
        self.ui_response_stream = ""
        self.materialized_ui_response_stream_len = 0
        self.full_ai_response = ""
        self.metadata = {}
        self.collected_attachments = []
        self.last_cognitive_segments = None
        self.cognitive_segments_log = []
        self.has_stream_tokens = False
        self.has_primary_stream_tokens = False
        self.parallel_streams = {}
        self.primary_stream_node = None
        self.live_tool_activity_observed = False
        self.live_tool_event_count = 0
        self.live_tool_call_ids = set()
        self.last_tool_event_stream_len = 0
        self._last_terminal_final_response_source = "empty"
        self._last_terminal_final_response_rung = "empty"

    async def process_event(self, event_data: str, attachment_handler=None) -> dict[str, Any] | None:
        """
        스트리밍 이벤트 처리

        Args:
            event_data: 원시 이벤트 데이터
            attachment_handler: 첨부파일 처리 핸들러

        Returns:
            처리된 이벤트 또는 None
        """
        # SSE 형식 확인 및 파싱
        parsed_event = self._parse_event(event_data)
        if not parsed_event:
            return {"raw": event_data}

        # 이벤트 타입별 처리
        event_type = parsed_event.get("event")

        if event_type == "ai_attachment":
            return await self._handle_ai_attachment(parsed_event, attachment_handler)

        elif event_type == "llm_token":
            self._handle_llm_token(parsed_event)
            return None  # 토큰은 원본 그대로 전달

        elif event_type in _LIVE_MEDIA_EVENT_FIELDS:
            self._capture_live_media_event(event_type=event_type, parsed_event=parsed_event)
            return None

        elif event_type in _FALLBACK_TEXT_STREAM_EVENT_TYPES:
            self._handle_fallback_text_token(parsed_event, event_type=event_type)
            return None

        elif event_type == "final_chunk":
            self._handle_final_chunk(parsed_event)
            return None  # 원본 그대로 전달

        elif event_type == "new_paragraph":
            self._commit_pending_stream_text_snapshot(close_segment=True, event="new_paragraph")
            return None

        elif event_type == "grounding_metadata":
            metadata_payload = parsed_event.get("data") or {}
            if metadata_payload:
                self.metadata["grounding_metadata"] = metadata_payload
                return {"event": "grounding_metadata", "data": metadata_payload}
            return None

        elif event_type == "pipeline_end":
            duplicate_control = self._maybe_drop_duplicate_terminal_event(event_type)
            if duplicate_control:
                return duplicate_control
            return self._handle_pipeline_end(parsed_event)

        elif event_type == "pipeline_interrupted":
            # ✅ 중단 시 자동 저장: pipeline_end와 동일하게 처리
            duplicate_control = self._maybe_drop_duplicate_terminal_event(event_type)
            if duplicate_control:
                return duplicate_control
            return self._handle_pipeline_interrupted(parsed_event)

        elif event_type == "cognitive_segments_update":
            data = parsed_event.get("data", {}) or {}
            segments = data.get("segments")
            if isinstance(segments, list):
                phases_ms: dict[str, int] = {}
                phase_started = time.perf_counter()
                # SSE 문자열 입력이면 `segments`는 방금 JSON 파싱으로 만들어진 고유
                # 트리라 방어적 클론이 불필요하다 (스냅샷당 O(전체 세그먼트) 딥클론
                # 1회 절약). dict 입력은 호출자가 트리를 계속 소유할 수 있어 클론한다.
                incoming_segments = segments if isinstance(event_data, str) else clone_json_value(segments)
                normalized_incoming_segments = self._prune_session_compaction_segments(incoming_segments)
                phases_ms["clone_prune"] = int((time.perf_counter() - phase_started) * 1000)
                phase_started = time.perf_counter()
                if not any(
                    isinstance(segment, dict) and str(segment.get("type") or "").strip().lower() == "content"
                    for segment in normalized_incoming_segments
                ):
                    normalized_incoming_segments = self._merge_pending_stream_text_into_segments(
                        segments=normalized_incoming_segments,
                        close_segment=True,
                        insert_before_existing=True,
                    )
                phases_ms["pending_text_merge"] = int((time.perf_counter() - phase_started) * 1000)
                phase_started = time.perf_counter()
                prev_log_len = len(self.cognitive_segments_log)
                next_log = append_cognitive_segments_snapshot(
                    self.cognitive_segments_log,
                    normalized_incoming_segments,
                    assume_log_entries_normalized=True,
                )
                appended_snapshot = len(next_log) > prev_log_len
                phases_ms["append_snapshot"] = int((time.perf_counter() - phase_started) * 1000)
                phase_started = time.perf_counter()
                next_log = self._trim_cognitive_segments_log(next_log)
                next_last_segments = (
                    next_log[-1].get("segments")
                    if next_log and isinstance(next_log[-1], dict)
                    else None
                )
                phases_ms["trim_log"] = int((time.perf_counter() - phase_started) * 1000)
                # 동일 스냅샷 재수신은 프론트로 재전달하지 않는다.  append 여부는
                # trim 이전 길이로 판정해, 48개 bounded log 상태에서도 거대한 최신
                # snapshot payload를 다시 deep-compare하지 않는다.
                if not appended_snapshot:
                    return None
                self.cognitive_segments_log = next_log
                normalized_segments = next_last_segments if isinstance(next_last_segments, list) else []
                if isinstance(normalized_segments, list):
                    phase_started = time.perf_counter()
                    self.last_cognitive_segments = clone_json_value(normalized_segments)
                    self._sync_materialized_ui_response_stream_len_from_segments(normalized_segments)
                    phases_ms["sync_materialized_stream"] = int((time.perf_counter() - phase_started) * 1000)
                    phase_started = time.perf_counter()
                    emit_segments = clone_json_value(normalized_segments)
                    phases_ms["emit_clone"] = int((time.perf_counter() - phase_started) * 1000)
                    return {
                        "event": "cognitive_segments_update",
                        "segments": emit_segments,
                        "internal_segments": normalized_segments,
                        "diagnostics": {
                            "incoming_segments_count": len(segments),
                            "segments_count": len(normalized_segments),
                            "appended_snapshot": True,
                            "duplicate_snapshot_dropped": False,
                            "log_length": len(next_log),
                            "phases_ms": phases_ms,
                        },
                    }
            return None

        elif event_type == "input_injection":
            # ✅ Input Injection: ConversationService에서 처리
            return {"event": "input_injection", "data": parsed_event.get("data", {})}

        elif event_type in {"input_consumed", "input_injection_turn_start"}:
            self.start_new_assistant_boundary()
            return {"event": event_type, "data": parsed_event.get("data", {})}

        elif event_type in _LIVE_TOOL_EVENT_TYPES:
            # `_capture_live_tool_event` owns the persistence/finality SSOT side
            # effects (last_cognitive_segments, cognitive_segments_log,
            # live_tool_call_ids); those are independent of what we emit. Emit the
            # tool event *typed* so Studio reduces it directly instead of
            # reconstructing tools by merging live snapshots against token/thinking
            # blocks. `internal_segments` is retained for the owner-scoped viewport
            # mirror + downstream persistence hint; `segments` (the live snapshot
            # emit) is dropped so the snapshot is no longer the live tool authority.
            live_segments = self._capture_live_tool_event(event_type=event_type, parsed_event=parsed_event)
            if isinstance(live_segments, list) and live_segments:
                return {
                    "event": "cognitive_segments_update",
                    "internal_segments": clone_json_value(live_segments),
                    "typed_tool_event": {
                        "event": event_type,
                        "data": clone_json_value(parsed_event.get("data")),
                    },
                    "diagnostics": {
                        "source_event": event_type,
                        "live_tool_event_projection": True,
                        "typed_tool_emit": True,
                    },
                }
            return None

        else:
            return None  # 기타 이벤트는 원본 그대로 전달

    def _parse_event(self, event_data: str) -> dict | None:
        """이벤트 데이터 파싱"""
        parsed_event = sse.parse_event_data(event_data)
        if isinstance(parsed_event, dict):
            return parsed_event
        return None

    @staticmethod
    def _build_drop_passthrough_control(*, reason: str, event_type: str) -> dict[str, str]:
        return {
            STREAM_HANDLER_CONTROL_KEY: STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH,
            "reason": reason,
            "event_type": event_type,
        }

    def _maybe_drop_duplicate_terminal_event(self, event_type: str) -> dict[str, str] | None:
        if self.last_terminal_event_name is not None:
            logger.warning(
                "[StreamHandler] Ignoring duplicate terminal event=%s (already handled=%s)",
                event_type,
                self.last_terminal_event_name,
            )
            return self._build_drop_passthrough_control(
                reason=STREAM_HANDLER_REASON_DUPLICATE_TERMINAL,
                event_type=event_type,
            )
        return None

    @staticmethod
    def _normalize_live_tool_text(value: Any) -> str:
        if value is None:
            return ""
        normalized = str(value).strip()
        return normalized

    @classmethod
    def _read_live_tool_call_id(cls, payload: dict[str, Any]) -> str:
        for key in ("tool_call_id", "call_id", "tool_use_id", "id"):
            normalized = cls._normalize_live_tool_text(payload.get(key))
            if normalized:
                return normalized
        return ""

    @classmethod
    def _read_live_tool_name(cls, payload: dict[str, Any]) -> str:
        for key in ("tool_name", "name"):
            normalized = cls._normalize_live_tool_text(payload.get(key))
            if normalized:
                return normalized
        return ""

    @staticmethod
    def _read_live_tool_args(payload: dict[str, Any]) -> dict[str, Any] | None:
        for key in ("tool_args", "arguments", "args"):
            raw_value = payload.get(key)
            if isinstance(raw_value, dict):
                return clone_json_value(raw_value)
            if isinstance(raw_value, str):
                trimmed = raw_value.strip()
                if not trimmed:
                    continue
                try:
                    parsed = json.loads(trimmed)
                except (TypeError, ValueError):
                    continue
                if isinstance(parsed, dict):
                    return parsed
        return None

    def _clone_live_segments(self) -> list[dict[str, Any]]:
        if isinstance(self.last_cognitive_segments, list):
            return clone_json_value(self.last_cognitive_segments)
        materialized_segments = materialize_cognitive_segments_from_metadata(self.metadata)
        if isinstance(materialized_segments, list):
            return clone_json_value(materialized_segments)
        return []

    @staticmethod
    def _shared_prefix_length(left: str, right: str) -> int:
        max_length = min(len(left), len(right))
        for idx in range(max_length):
            if left[idx] != right[idx]:
                return idx
        return max_length

    def _normalize_materialized_ui_response_stream_len(self) -> str:
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        if self.materialized_ui_response_stream_len < 0:
            self.materialized_ui_response_stream_len = 0
        if self.materialized_ui_response_stream_len > len(streamed_text):
            self.materialized_ui_response_stream_len = len(streamed_text)
        return streamed_text

    def _read_pending_stream_text(self) -> str:
        streamed_text = self._normalize_materialized_ui_response_stream_len()
        if not streamed_text:
            return ""
        return streamed_text[self.materialized_ui_response_stream_len :]

    def _sync_materialized_ui_response_stream_len_from_segments(self, segments: list[dict[str, Any]] | None) -> None:
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        if not streamed_text:
            self.materialized_ui_response_stream_len = 0
            return
        rendered_text = materialize_stream_text_from_cognitive_segments(segments or [])
        if not rendered_text:
            self.materialized_ui_response_stream_len = 0
            return
        if streamed_text.startswith(rendered_text):
            self.materialized_ui_response_stream_len = len(rendered_text)
            return
        if rendered_text.startswith(streamed_text):
            self.materialized_ui_response_stream_len = len(streamed_text)
            return
        self.materialized_ui_response_stream_len = self._shared_prefix_length(streamed_text, rendered_text)

    @staticmethod
    def _merge_text_into_content_segment(
        segments: list[dict[str, Any]],
        *,
        text: str,
        close_segment: bool,
        segments_owned: bool = False,
    ) -> list[dict[str, Any]]:
        if not text:
            return segments
        # segments_owned=True means the caller owns the list container and only
        # requires the touched segment dict to be copied before mutation
        # (copy-on-write); shared untouched segment dicts stay referenced.
        next_segments = segments if segments_owned else clone_json_value(segments)
        if next_segments:
            last_segment = next_segments[-1]
            if isinstance(last_segment, dict) and str(last_segment.get("type") or "").strip().lower() == "content":
                existing_text = extract_text(last_segment.get("text")) or extract_text(last_segment.get("content"))
                last_segment = clone_json_value(last_segment)
                last_segment["text"] = f"{existing_text}{text}"
                last_segment.pop("content", None)
                if close_segment or bool(last_segment.get("isClosed")):
                    last_segment["isClosed"] = True
                next_segments[-1] = last_segment
                return next_segments
        next_segments.append({"type": "content", "text": text, "isClosed": close_segment})
        return next_segments

    def _merge_pending_stream_text_into_segments(
        self,
        *,
        segments: list[dict[str, Any]] | None,
        close_segment: bool,
        insert_before_existing: bool = False,
        segments_owned: bool = False,
    ) -> list[dict[str, Any]]:
        if isinstance(segments, list):
            next_segments = segments if segments_owned else clone_json_value(segments)
        else:
            next_segments = []
        pending_text = self._read_pending_stream_text()
        if not pending_text:
            return next_segments
        if insert_before_existing:
            content_segments = self._merge_text_into_content_segment(
                [],
                text=pending_text,
                close_segment=close_segment,
            )
            streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
            self.materialized_ui_response_stream_len = len(streamed_text)
            return [*content_segments, *next_segments]
        next_segments = self._merge_text_into_content_segment(
            next_segments,
            text=pending_text,
            close_segment=close_segment,
            segments_owned=True,
        )
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        self.materialized_ui_response_stream_len = len(streamed_text)
        return next_segments

    def _commit_live_segments_snapshot(
        self, *, segments: list[dict[str, Any]], event: str, segments_owned: bool = False
    ) -> None:
        # segments_owned=True: the caller hands over ownership of the list, so the
        # pruned list becomes the new state without defensive deep clones. The
        # cognitive_segments_log below stays isolated either way because
        # append_cognitive_segments_snapshot deep-copies every segment while
        # normalizing.
        if segments_owned:
            normalized_segments = self._prune_session_compaction_segments(segments)
            self.last_cognitive_segments = normalized_segments
        else:
            normalized_segments = self._prune_session_compaction_segments(clone_json_value(segments))
            self.last_cognitive_segments = clone_json_value(normalized_segments)
        next_log = append_cognitive_segments_snapshot(
            self.cognitive_segments_log,
            normalized_segments,
            event=event,
            # This handler only ever stores logs produced by this module (and
            # _trim_cognitive_segments_log re-sequences 1..N), so the append
            # fast path applies; the shape predicate still falls back to the
            # full normalizer for any log seeded from an unknown source.
            assume_log_entries_normalized=True,
        )
        self.cognitive_segments_log = self._trim_cognitive_segments_log(next_log)
        self._sync_materialized_ui_response_stream_len_from_segments(normalized_segments)

    def _commit_pending_stream_text_snapshot(self, *, close_segment: bool, event: str) -> None:
        live_segments = self._clone_live_segments()
        if live_segments:
            # Terminal metadata can arrive after token streaming with an already-materialized
            # cognitive snapshot.  Sync before reading pending text so the streamed text is
            # not appended again to the same content segment at pipeline_end.
            self._sync_materialized_ui_response_stream_len_from_segments(live_segments)

        pending_text = self._read_pending_stream_text()
        if not pending_text:
            return
        segments = self._merge_pending_stream_text_into_segments(
            segments=live_segments,
            close_segment=close_segment,
        )
        self._commit_live_segments_snapshot(segments=segments, event=event)

    @classmethod
    def _find_live_tool_segment_index(
        cls,
        segments: list[dict[str, Any]],
        *,
        tool_call_id: str,
        tool_name: str,
    ) -> int:
        if tool_call_id:
            for idx in range(len(segments) - 1, -1, -1):
                segment = segments[idx]
                if not isinstance(segment, dict):
                    continue
                if cls._normalize_live_tool_text(segment.get("tool_call_id")) == tool_call_id:
                    return idx
        if tool_name:
            for idx in range(len(segments) - 1, -1, -1):
                segment = segments[idx]
                if not isinstance(segment, dict):
                    continue
                if cls._normalize_live_tool_text(segment.get("tool_name")) == tool_name:
                    return idx
        return -1

    @staticmethod
    def _copy_live_tool_context(source: dict[str, Any], target: dict[str, Any]) -> None:
        for key in (
            "step",
            "processor_name",
            "processor_id",
            "node_id",
            "provider",
            "group_id",
            "recursion_id",
            "output_type",
            "hide_tool_call",
            "artifact_data",
            "saved_images",
            "saved_videos",
            "saved_audios",
        ):
            if key in source and source.get(key) is not None:
                target[key] = clone_json_value(source.get(key))

    def _capture_live_media_event(self, *, event_type: str, parsed_event: dict[str, Any]) -> None:
        payload = parsed_event.get("data")
        if not isinstance(payload, dict):
            return
        field_name = _LIVE_MEDIA_EVENT_FIELDS.get(str(event_type or "").strip().lower())
        if not field_name:
            return

        field_value = payload.get(field_name)
        if not isinstance(field_value, dict):
            field_value = {
                key: clone_json_value(payload.get(key))
                for key in (
                    "url",
                    "reference",
                    "file_url",
                    "image_url",
                    "audio_url",
                    "video_url",
                    "b64_json",
                    "data",
                    "mime_type",
                    "media_type",
                    "filename",
                    "name",
                )
                if payload.get(key) not in (None, "", [])
            }
        if not field_value:
            return

        segment: dict[str, Any] = {"type": str(event_type or "").strip().lower(), field_name: clone_json_value(field_value)}
        for key in ("step", "processor_name", "processor_id", "node_id", "provider", "group_id", "recursion_id"):
            if payload.get(key) not in (None, "", []):
                segment[key] = clone_json_value(payload.get(key))

        segments = self._merge_pending_stream_text_into_segments(
            segments=self._clone_live_segments(),
            close_segment=True,
        )
        segments.append(segment)
        self._commit_live_segments_snapshot(segments=segments, event=event_type)

    def _capture_live_tool_event(self, *, event_type: str, parsed_event: dict[str, Any]) -> list[dict[str, Any]] | None:
        payload = parsed_event.get("data")
        if not isinstance(payload, dict):
            return None

        self.live_tool_activity_observed = True
        self.live_tool_event_count += 1
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        self.last_tool_event_stream_len = len(streamed_text)
        tool_call_id = self._read_live_tool_call_id(payload)
        tool_name = self._read_live_tool_name(payload)
        if not tool_call_id and not tool_name:
            return None

        data_payload = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        tool_args = self._read_live_tool_args(payload)
        is_progress_only_event = event_type in _LIVE_TOOL_PROGRESS_ONLY_EVENT_TYPES or (
            event_type == "tool_call_start" and tool_args is None
        )

        # Copy-on-write working copy: tool events arrive several times per tool
        # call and the accumulated segments can embed large tool results, so a
        # full deep clone per event is O(turn_size) and was the measured
        # event-loop bottleneck. Copy the list container only; every segment
        # dict that gets mutated below is cloned individually first.
        if isinstance(self.last_cognitive_segments, list):
            working_segments: list[dict[str, Any]] = list(self.last_cognitive_segments)
        else:
            working_segments = self._clone_live_segments()
        segments = self._merge_pending_stream_text_into_segments(
            segments=working_segments,
            close_segment=True,
            segments_owned=True,
        )
        segment_index = self._find_live_tool_segment_index(
            segments,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
        )
        existing_segment = segments[segment_index] if segment_index >= 0 else None
        if isinstance(existing_segment, dict):
            # Clone the touched segment before mutation: it may still be shared
            # with the previous committed snapshot (copy-on-write contract).
            existing_segment = clone_json_value(existing_segment)
        else:
            existing_segment = None

        is_native_event = event_type.startswith("native_")
        is_result_event = event_type in {"tool_result", "tool_error", "native_tool_result"}
        is_committed_call_event = event_type in _LIVE_TOOL_COMMITTED_CALL_EVENT_TYPES or (
            event_type == "tool_call_start" and tool_args is not None
        )
        if tool_args is None and is_native_event and not is_result_event and data_payload:
            tool_args = clone_json_value(data_payload)
        if (
            is_progress_only_event
            and event_type not in {"native_tool_update"}
            and existing_segment is None
            and not segments
        ):
            # Progress-only tool activity without a started/committed tool call is
            # activity chrome, not cognitiveSegments truth, so it must stay off the
            # snapshot path (a `tool_call_partial` storm must not build/persist a
            # snapshot per event). A bare `tool_call_start` is a transient "starting"
            # signal: it is delivered to Studio as a passthrough typed event (which
            # creates the live tool block and receives streaming partial_arguments),
            # so it needs no backend cognitive segment; the committed `tool_call`
            # that follows is what becomes the persisted segment.
            # Native tool updates are the exception: OpenAI-compatible providers may
            # emit source-owned native progress as the first visible native-tool
            # event, so it must create a live native_tool_call segment.
            return None
        if existing_segment is None:
            existing_segment = {
                "type": "native_tool_result" if is_native_event and is_result_event else "native_tool_call" if is_native_event else "tool_output" if is_result_event else "tool_call"
            }
            segments.append(existing_segment)
            segment_index = len(segments) - 1

        if tool_call_id:
            existing_segment["tool_call_id"] = tool_call_id
        if tool_name:
            existing_segment["tool_name"] = tool_name
        if tool_args is not None:
            existing_segment["tool_args"] = tool_args
        self._copy_live_tool_context(payload, existing_segment)

        if is_progress_only_event:
            existing_segment["type"] = "native_tool_call" if is_native_event else "tool_call"
            existing_segment["live_progress_only"] = True
            existing_segment["completed"] = False
            existing_segment["isExecuting"] = True
            existing_segment["status"] = (
                self._normalize_live_tool_text(payload.get("status"))
                or self._normalize_live_tool_text(data_payload.get("status"))
                or "generating"
            )
            partial_arguments = payload.get("partial_arguments")
            if partial_arguments is not None:
                existing_segment["partial_arguments"] = clone_json_value(partial_arguments)
                existing_segment["tool_args"] = clone_json_value(partial_arguments)
        elif is_committed_call_event:
            # Industry-standard provider stream contract:
            # start/partial/delta events are live progress only.  Only a
            # provider-committed/executable tool_call may become an open turn
            # blocker.  See Codex OutputItemDone and Claude content_block_stop
            # patterns; partial-only tool calls must not poison terminal
            # finality as unresolved canonical tool_use.
            if tool_call_id:
                self.live_tool_call_ids.add(tool_call_id)
            if existing_segment.get("type") in {"tool_output", "native_tool_result"}:
                existing_segment["type"] = "native_tool_call" if is_native_event else "tool_call"
            existing_segment["completed"] = False
            existing_segment["isExecuting"] = True
            existing_segment["status"] = self._normalize_live_tool_text(payload.get("status")) or "running"
            existing_segment.pop("live_progress_only", None)
        elif event_type == "tool_error":
            resolved_tool_call_id = tool_call_id or self._normalize_live_tool_text(existing_segment.get("tool_call_id"))
            if resolved_tool_call_id:
                self.live_tool_call_ids.discard(resolved_tool_call_id)
            existing_segment["type"] = "tool_call"
            existing_segment["completed"] = True
            existing_segment["isExecuting"] = False
            existing_segment["status"] = "error"
            error_text = self._normalize_live_tool_text(payload.get("error")) or self._normalize_live_tool_text(
                payload.get("message")
            )
            if error_text:
                existing_segment["error"] = error_text
        else:
            resolved_tool_call_id = tool_call_id or self._normalize_live_tool_text(existing_segment.get("tool_call_id"))
            if resolved_tool_call_id:
                self.live_tool_call_ids.discard(resolved_tool_call_id)
            has_explicit_result = "result" in payload
            result_payload = payload.get("result") if has_explicit_result else None
            if not has_explicit_result and "output" in payload:
                result_payload = payload.get("output")
            if not has_explicit_result and result_payload is None and data_payload:
                result_payload = data_payload
            if result_payload is not None:
                existing_segment["result"] = clone_json_value(result_payload)
            existing_segment["completed"] = bool(payload.get("completed", True))
            existing_segment["isExecuting"] = False
            existing_segment["status"] = (
                self._normalize_live_tool_text(payload.get("status"))
                or self._normalize_live_tool_text(data_payload.get("status"))
                or "completed"
            )
            if existing_segment.get("type") in {"tool_output", "native_tool_result"}:
                existing_segment["type"] = "native_tool_result" if is_native_event else "tool_output"

        segments[segment_index] = existing_segment
        self._commit_live_segments_snapshot(segments=segments, event=event_type, segments_owned=True)
        # The caller (`process_event` live-tool branch) deep-clones this return
        # value once for the emitted payload, so returning the committed state
        # directly is safe and avoids a redundant full-snapshot clone.
        return self.last_cognitive_segments if isinstance(self.last_cognitive_segments, list) else segments

    @staticmethod
    def _canonical_tool_row_count(canonical_transcript: Any) -> int:
        if not isinstance(canonical_transcript, list):
            return 0
        return sum(
            1
            for row in canonical_transcript
            if isinstance(row, dict) and str(row.get("role") or "").strip().lower() == "tool"
        )

    @staticmethod
    def _canonical_last_tool_row_index(canonical_transcript: Any) -> int:
        if not isinstance(canonical_transcript, list):
            return -1
        last_tool_index = -1
        for idx, row in enumerate(canonical_transcript):
            if isinstance(row, dict) and str(row.get("role") or "").strip().lower() == "tool":
                last_tool_index = idx
        return last_tool_index

    @staticmethod
    def _canonical_resolved_tool_call_ids(canonical_transcript: Any) -> set[str]:
        """Return tool ids that canonical_turn_transcript already resolved.

        Live tool events are only a current-turn projection.  At terminal time the
        canonical transcript can contain a durable tool row even when the matching
        live ``tool_result`` event was compacted, omitted, or de-duplicated.  Those
        ids must not remain as stale open ids that downgrade a completed turn.
        """
        if not isinstance(canonical_transcript, list):
            return set()
        resolved: set[str] = set()
        for row in canonical_transcript:
            if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "tool":
                continue
            tool_call_id = str(row.get("tool_call_id") or "").strip()
            if tool_call_id:
                resolved.add(tool_call_id)
        return resolved

    @staticmethod
    def _canonical_assistant_row_has_tool_activity(row: dict[str, Any]) -> bool:
        tool_calls = row.get("tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            return True
        content = row.get("content")
        return bool(
            isinstance(content, list)
            and any(
                isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
                for part in content
            )
        )

    @staticmethod
    def _canonical_assistant_row_visible_content(row: dict[str, Any]) -> UniversalContent:
        content = row.get("content")
        if not isinstance(content, list):
            return ""
        visible_parts = [
            clone_json_value(part)
            for part in content
            if not (
                isinstance(part, dict)
                and str(part.get("type") or "").strip().lower() in {"tool_use", "thinking"}
            )
        ]
        return ensure_ucf(visible_parts) if visible_parts else ""

    @classmethod
    def _canonical_has_tool_activity(cls, canonical_transcript: Any) -> bool:
        if not isinstance(canonical_transcript, list):
            return False
        for row in canonical_transcript:
            if not isinstance(row, dict):
                continue
            role = str(row.get("role") or "").strip().lower()
            if role == "tool":
                return True
            if role != "assistant":
                continue
            if cls._canonical_assistant_row_has_tool_activity(row):
                return True
        return False

    @classmethod
    def _canonical_post_tool_tail_and_source(
        cls,
        canonical_transcript: Any,
        *,
        open_tool_call_ids: set[str],
    ) -> tuple[UniversalContent, str, int]:
        if not isinstance(canonical_transcript, list) or not canonical_transcript:
            return "", "none", -1

        last_tool_index = cls._canonical_last_tool_row_index(canonical_transcript)
        if last_tool_index < 0:
            return "", "pre_tool_stub" if open_tool_call_ids else "none", last_tool_index

        collected: list[Any] = []
        saw_tool_assistant_text = False
        for row in canonical_transcript[last_tool_index + 1 :]:
            if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "assistant":
                continue
            visible_content = cls._canonical_assistant_row_visible_content(row)
            has_visible = not cls._is_empty_ucf(visible_content)
            if cls._canonical_assistant_row_has_tool_activity(row):
                if has_visible:
                    saw_tool_assistant_text = True
                continue
            if has_visible:
                collected.append(clone_json_value(visible_content))

        if open_tool_call_ids and not collected:
            return "", "pre_tool_stub" if saw_tool_assistant_text else "none", last_tool_index
        if not collected:
            return "", "pre_tool_stub" if saw_tool_assistant_text else "none", last_tool_index
        if len(collected) == 1:
            return ensure_ucf(collected[0]), "post_tool", last_tool_index
        merged_text = "\n\n".join(text for text in (extract_text(part).strip() for part in collected) if text)
        return (ensure_ucf(merged_text) if merged_text else ensure_ucf(collected)), "post_tool", last_tool_index

    @staticmethod
    def _segment_has_tool_activity(segment: Any) -> bool:
        if not isinstance(segment, dict):
            return False
        if is_progress_only_tool_activity_segment(segment):
            return False
        segment_type = segment.get("type")
        return is_tool_call_segment_type(segment_type) or is_tool_result_segment_type(segment_type)

    @classmethod
    def _segment_tool_result_count(cls, segments: Any) -> int:
        if not isinstance(segments, list):
            return 0
        return sum(
            1
            for segment in segments
            if isinstance(segment, dict) and is_resolved_tool_activity_segment(segment)
        )

    @classmethod
    def _segments_have_tool_activity(cls, segments: Any) -> bool:
        if not isinstance(segments, list):
            return False
        return any(cls._segment_has_tool_activity(segment) for segment in segments)

    @staticmethod
    def _segment_visible_payload(segment: dict[str, Any]) -> Any:
        renderable_part = renderable_segment_to_ucf_part(segment)
        if renderable_part is not None:
            return renderable_part
        for key in ("content", "text", "output", "message"):
            candidate = segment.get(key)
            if has_visible_content(candidate):
                return candidate
        return None

    @staticmethod
    def _payload_is_background_handoff(payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        status = str(payload.get("status") or "").strip().lower()
        if status not in _BACKGROUND_HANDOFF_STATUSES:
            return False
        if payload.get("auto_background") is True:
            return True
        if payload.get("command_pending") is True:
            return True
        if str(payload.get("command_id") or "").strip():
            return True
        if str(payload.get("task_id") or "").strip():
            return True
        return False

    @classmethod
    def _tool_segment_is_background_handoff(cls, segment: Any) -> bool:
        if not isinstance(segment, dict):
            return False
        if cls._payload_is_background_handoff(segment):
            return True
        for key in ("result", "output", "content", "data"):
            if cls._payload_is_background_handoff(segment.get(key)):
                return True
        return False

    @classmethod
    def _segments_include_background_handoff(cls, segments: Any) -> bool:
        return bool(isinstance(segments, list) and any(cls._tool_segment_is_background_handoff(segment) for segment in segments))

    @staticmethod
    def _normalize_post_tool_text(value: Any) -> str:
        return " ".join(extract_text(value).split())

    @classmethod
    def _visible_text_from_segment(cls, segment: dict[str, Any]) -> str:
        payload = cls._segment_visible_payload(segment)
        if payload in (None, "", []):
            return ""
        return cls._normalize_post_tool_text(payload)

    @classmethod
    def _pre_tool_visible_texts_from_segments(cls, segments: Any) -> list[str]:
        if not isinstance(segments, list) or not segments:
            return []
        last_tool_index = -1
        for idx, segment in enumerate(segments):
            if cls._segment_has_tool_activity(segment):
                last_tool_index = idx
        if last_tool_index < 0:
            return []
        texts: list[str] = []
        for segment in segments[:last_tool_index]:
            if not isinstance(segment, dict) or cls._segment_has_tool_activity(segment):
                continue
            text = cls._visible_text_from_segment(segment)
            if text:
                texts.append(text)
        return texts

    @classmethod
    def _pre_tool_visible_texts_from_canonical_transcript(cls, canonical_transcript: Any) -> list[str]:
        if not isinstance(canonical_transcript, list) or not canonical_transcript:
            return []
        last_tool_activity_index = -1
        for idx, row in enumerate(canonical_transcript):
            if not isinstance(row, dict):
                continue
            role = str(row.get("role") or "").strip().lower()
            if role == "tool" or (role == "assistant" and cls._canonical_assistant_row_has_tool_activity(row)):
                last_tool_activity_index = idx
        if last_tool_activity_index < 0:
            return []
        texts: list[str] = []
        for row in canonical_transcript[: last_tool_activity_index + 1]:
            if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "assistant":
                continue
            visible_content = cls._canonical_assistant_row_visible_content(row)
            text = cls._normalize_post_tool_text(visible_content)
            if text:
                texts.append(text)
        return texts

    @classmethod
    def _is_stale_pre_tool_terminal_output(
        cls,
        *,
        output: Any,
        segments: Any,
        canonical_transcript: Any,
    ) -> bool:
        output_text = cls._normalize_post_tool_text(output)
        if not output_text:
            return False
        pre_tool_texts = [
            *cls._pre_tool_visible_texts_from_canonical_transcript(canonical_transcript),
            *cls._pre_tool_visible_texts_from_segments(segments),
        ]
        return any(output_text == pre_tool_text for pre_tool_text in pre_tool_texts)

    @classmethod
    def _post_tool_tail_from_segments(cls, segments: Any) -> UniversalContent:
        if not isinstance(segments, list) or not segments:
            return ""

        last_tool_index = -1
        for idx, segment in enumerate(segments):
            if cls._segment_has_tool_activity(segment):
                last_tool_index = idx

        if last_tool_index < 0:
            return ""

        tail_parts: list[Any] = []
        for segment in segments[last_tool_index + 1 :]:
            if not isinstance(segment, dict):
                continue
            if cls._segment_has_tool_activity(segment):
                continue
            payload = cls._segment_visible_payload(segment)
            if payload not in (None, "", []):
                tail_parts.append(clone_json_value(payload))

        if not tail_parts:
            return ""
        if len(tail_parts) == 1:
            return ensure_ucf(tail_parts[0])
        merged_text = "\n\n".join(text for text in (extract_text(part).strip() for part in tail_parts) if text)
        return ensure_ucf(merged_text) if merged_text else ensure_ucf(tail_parts)

    def _post_tool_tail_from_stream(self) -> str:
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        if not streamed_text:
            self.last_tool_event_stream_len = 0
            return ""
        boundary = int(self.last_tool_event_stream_len or 0)
        if boundary < 0:
            boundary = 0
        if boundary > len(streamed_text):
            boundary = len(streamed_text)
        self.last_tool_event_stream_len = boundary
        return streamed_text[boundary:]

    @staticmethod
    def _read_int_diagnostic(metadata: dict[str, Any], data: dict[str, Any], keys: tuple[str, ...]) -> int:
        candidates: list[Any] = []
        for key in keys:
            candidates.append(data.get(key))
            candidates.append(metadata.get(key))
        stream_error = metadata.get("stream_error")
        if isinstance(stream_error, dict):
            for key in keys:
                candidates.append(stream_error.get(key))
        for candidate in candidates:
            try:
                return max(int(candidate), 0)
            except (TypeError, ValueError):
                continue
        return 0

    @classmethod
    def _read_continuation_retry_count(cls, metadata: dict[str, Any], data: dict[str, Any]) -> int:
        return cls._read_int_diagnostic(
            metadata,
            data,
            (
                "continuation_retry_count",
                "post_tool_final_continuation_retries",
            ),
        )

    @classmethod
    def _read_continuation_retry_budget(cls, metadata: dict[str, Any], data: dict[str, Any]) -> int:
        return cls._read_int_diagnostic(
            metadata,
            data,
            (
                "continuation_retry_budget",
                "post_tool_final_continuation_retry_budget",
                "max_post_tool_final_continuation_retries",
            ),
        )

    @staticmethod
    def _build_terminal_finalization_stream_error(
        diagnostics: dict[str, Any],
        *,
        reason: str,
        partial_output: UniversalContent,
    ) -> dict[str, Any]:
        partial_output_text = extract_text(partial_output).strip()
        partial_output_payload: dict[str, Any] = {
            "partial_output_preserved": bool(partial_output_text),
            "partial_output_text_len": len(partial_output_text),
        }
        if partial_output_text:
            partial_output_payload["partial_output_preview"] = partial_output_text[:500]
            if len(partial_output_text) <= _STREAM_ERROR_PARTIAL_OUTPUT_INLINE_TEXT_LIMIT:
                partial_output_payload["partial_output"] = clone_json_value(partial_output)

        terminal_blocked_reason = str(diagnostics.get("terminal_blocked_reason") or "")
        provider_lifecycle_block = terminal_blocked_reason in {
            PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON,
            PROVIDER_RESPONSE_NON_TERMINAL_REASON,
        }
        diagnostic = (
            "provider_response_not_terminal_at_finalization"
            if provider_lifecycle_block
            else POST_TOOL_FINAL_MISSING_DIAGNOSTIC
        )
        error_message = (
            "Provider response did not reach a terminal success status before KAIT finalization."
            if provider_lifecycle_block
            else "Tool activity was observed but no final assistant content was produced after tool execution."
        )
        diagnostics_copy = clone_json_value(diagnostics)
        diagnostics_copy.pop("post_tool_assistant_tail", None)
        return {
            "error": error_message,
            "reason": reason,
            "normalized_reason": reason,
            "stream_cutoff_fault_domain": "provider_lifecycle" if provider_lifecycle_block else "runtime_terminal_finalization",
            "stream_cutoff_kind": terminal_blocked_reason or diagnostic,
            "transition_reason": reason,
            "diagnostic": diagnostic,
            **partial_output_payload,
            **diagnostics_copy,
        }

    def _build_post_tool_finalization_diagnostics(
        self,
        *,
        data: dict[str, Any],
        final_response: UniversalContent,
        event_name: str,
    ) -> dict[str, Any]:
        canonical_transcript = self.metadata.get("canonical_turn_transcript")
        has_canonical_turn_transcript = isinstance(canonical_transcript, list) and bool(canonical_transcript)
        canonical_tool_activity = self._canonical_has_tool_activity(canonical_transcript)
        open_tool_call_ids: set[str] = set(self.live_tool_call_ids)
        if has_canonical_turn_transcript:
            canonical_unresolved_tool_call_ids = {
                str(tool_id) for tool_id in collect_unresolved_tool_turn_ids(canonical_transcript)
            }
            # canonical_turn_transcript is the terminal durability owner.  If it
            # already has a tool row for an id that is still open only in the
            # live Segment projection, the live id is stale and must not block
            # successful finalization.  Re-add truly unresolved canonical ids
            # afterwards so real pending tool turns still fail closed.
            open_tool_call_ids.difference_update(
                self._canonical_resolved_tool_call_ids(canonical_transcript)
            )
            open_tool_call_ids.update(canonical_unresolved_tool_call_ids)
        canonical_tail, canonical_tail_source, last_tool_row_index = self._canonical_post_tool_tail_and_source(
            canonical_transcript,
            open_tool_call_ids=open_tool_call_ids,
        )

        segments = materialize_cognitive_segments_from_metadata(self.metadata)
        segment_tail = self._post_tool_tail_from_segments(segments)
        segment_tool_activity = self._segments_have_tool_activity(segments)
        background_handoff_observed = self._segments_include_background_handoff(segments)
        stream_tail = self._post_tool_tail_from_stream()
        generic_tool_activity = bool(
            self.metadata.get("generic_function_call_activity_observed")
            or self.metadata.get("generic_function_call_ids")
        )
        # Generic function-call metadata can be emitted by OpenAI Responses for
        # argument deltas / output_item.added before a complete output_item.done
        # exists.  It is diagnostic/live-progress evidence, not by itself
        # committed tool activity for terminal-finality purposes.
        committed_tool_activity = bool(
            self.live_tool_call_ids
            or canonical_tool_activity
            or segment_tool_activity
        )
        canonical_tail_text_len = len(extract_text(canonical_tail).strip())
        segment_tail_text_len = len(extract_text(segment_tail).strip())
        stream_tail_text_len = len(stream_tail.strip())
        final_response_text_len = len(extract_text(final_response).strip())
        response_status = data.get("response_status") or self.metadata.get("response_status")
        provider_response_terminal = is_provider_response_terminal(response_status)
        # Terminal finality must be decided from the authoritative pending-tool
        # contract, not from an unqualified live UI/progress projection.  When no
        # canonical_turn_transcript exists yet, a live open id can only be a
        # blocking pending tool if there is no provider-terminal post-tool
        # assistant tail.  If such a tail exists, the live id is diagnostics-only
        # evidence about projection lag, not an execution authority.
        live_projection_lagging_tool_ids = bool(
            provider_response_terminal
            and not has_canonical_turn_transcript
            and open_tool_call_ids
            and self.live_tool_activity_observed
            and stream_tail.strip()
            and not self._is_empty_ucf(final_response)
            and not self._is_stale_pre_tool_terminal_output(
                output=final_response,
                segments=segments,
                canonical_transcript=canonical_transcript,
            )
        )
        canonical_tail_available = bool(canonical_tool_activity and not self._is_empty_ucf(canonical_tail))
        canonical_tail_clears_stale_live_ids = bool(
            provider_response_terminal
            and has_canonical_turn_transcript
            and canonical_tail_available
            and open_tool_call_ids
        )
        blocking_open_tool_call_ids = set(open_tool_call_ids)
        if live_projection_lagging_tool_ids or canonical_tail_clears_stale_live_ids:
            blocking_open_tool_call_ids.clear()
        terminal_final_output_available = bool(
            provider_response_terminal
            and not blocking_open_tool_call_ids
            and not self._is_empty_ucf(final_response)
            and not self._is_stale_pre_tool_terminal_output(
                output=final_response,
                segments=segments,
                canonical_transcript=canonical_transcript,
            )
        )
        has_valid_stream_tail = bool(
            provider_response_terminal
            and not blocking_open_tool_call_ids
            and self.live_tool_activity_observed
            and stream_tail.strip()
        )
        structured_tail_available = (
            not self._is_empty_ucf(canonical_tail) if canonical_tool_activity else not self._is_empty_ucf(segment_tail)
        )
        has_post_tool_tail = bool(
            provider_response_terminal
            and not blocking_open_tool_call_ids
            and (structured_tail_available or has_valid_stream_tail or terminal_final_output_available)
        )
        post_tool_assistant_tail_len = canonical_tail_text_len if canonical_tool_activity else segment_tail_text_len
        assistant_tail_source = canonical_tail_source if canonical_tool_activity else (
            "post_tool" if not self._is_empty_ucf(segment_tail) else "none"
        )
        post_tool_assistant_tail: UniversalContent = canonical_tail if canonical_tool_activity else segment_tail
        if has_valid_stream_tail and not structured_tail_available:
            post_tool_assistant_tail_len = stream_tail_text_len
            assistant_tail_source = "post_tool_stream"
            post_tool_assistant_tail = ensure_ucf(stream_tail)
        if terminal_final_output_available and not structured_tail_available and not has_valid_stream_tail:
            post_tool_assistant_tail_len = final_response_text_len
            assistant_tail_source = "terminal_final_response"
            post_tool_assistant_tail = clone_json_value(final_response)
        if not provider_response_terminal and assistant_tail_source == "post_tool":
            assistant_tail_source = "stale_cognitive_segments" if not canonical_tool_activity else "pre_tool_stub"

        continuation_retry_count = self._read_continuation_retry_count(self.metadata, data)
        continuation_retry_budget = self._read_continuation_retry_budget(self.metadata, data)
        diagnostics = {
            "has_tool_activity": committed_tool_activity,
            "background_tool_handoff_observed": background_handoff_observed,
            "diagnostic_live_or_generic_tool_progress_observed": bool(
                self.live_tool_activity_observed or generic_tool_activity
            ),
            "resolved_tool_rows_count": self._canonical_tool_row_count(canonical_transcript)
            + self._segment_tool_result_count(segments),
            "has_canonical_turn_transcript": has_canonical_turn_transcript,
            "final_response_source": self._last_terminal_final_response_source,
            "final_response_text_len": final_response_text_len,
            "post_tool_assistant_tail_len": post_tool_assistant_tail_len,
            "post_tool_assistant_tail": clone_json_value(post_tool_assistant_tail),
            "has_post_tool_assistant_tail": has_post_tool_tail,
            "continuation_retry_count": continuation_retry_count,
            "continuation_retry_budget": continuation_retry_budget,
            "continuation_retry_exhausted": bool(
                continuation_retry_budget > 0 and continuation_retry_count >= continuation_retry_budget
            ),
            "open_tool_call_ids": sorted(blocking_open_tool_call_ids),
            "diagnostic_live_projection_lagging_tool_call_ids": sorted(open_tool_call_ids)
            if (live_projection_lagging_tool_ids or canonical_tail_clears_stale_live_ids)
            else [],
            "execution_id": data.get("execution_id") or self.metadata.get("execution_id"),
            "turn_id": data.get("turn_id") or self.metadata.get("turn_id"),
            "openai_response_id": data.get("openai_response_id") or self.metadata.get("openai_response_id"),
            "response_status": response_status,
            "provider_response_terminal": provider_response_terminal,
            "provider_response_blocked_reason": provider_response_blocked_reason(response_status),
            "terminal_blocked_reason": None,
            "last_tool_row_index": last_tool_row_index,
            "assistant_tail_source": assistant_tail_source,
            "was_pipeline_end_downgraded": False,
            "live_tool_event_count": self.live_tool_event_count,
            "live_tool_activity_observed": self.live_tool_activity_observed,
            "last_tool_event_stream_len": self.last_tool_event_stream_len,
            "post_tool_stream_tail_len": stream_tail_text_len,
            "final_response_rung": self._last_terminal_final_response_rung,
            "terminal_final_output_available": terminal_final_output_available,
            "verified_worker_wait_runtime_yield": is_graph_authorized_worker_wait_silent_close_event(
                event_name,
                data,
            ),
        }
        diagnostics["terminal_blocked_reason"] = terminal_blocked_reason_from_diagnostics(diagnostics)
        retry_evidence_missing = bool(
            diagnostics["terminal_blocked_reason"] == POST_TOOL_FINAL_MISSING_DIAGNOSTIC
            and continuation_retry_count < 1
        )
        diagnostics["continuation_retry_required"] = bool(
            diagnostics["terminal_blocked_reason"] == POST_TOOL_FINAL_MISSING_DIAGNOSTIC
        )
        diagnostics["continuation_retry_evidence_missing"] = retry_evidence_missing
        if retry_evidence_missing:
            diagnostics["terminal_contract_violation"] = "post_tool_final_missing_without_continuation_retry"
        return diagnostics

    async def _handle_ai_attachment(self, parsed_event: dict, attachment_handler) -> dict | None:
        """AI 첨부파일 처리"""
        data = parsed_event.get("data", {}) or {}

        if not attachment_handler:
            self.collected_attachments.append(data)
            return None

        try:
            # 첨부파일 정규화 및 영구 저장 (비동기 파싱 포함)
            persisted = await attachment_handler.normalize_attachments_async([data], persist=True) or []
            if persisted:
                safe_att = persisted[0]
                self.collected_attachments.append(safe_att)
                # 교체하여 반환 (만료 없는 /files URL 보장, parsed_text 포함 가능)
                return {"event": "ai_attachment", "data": safe_att}
        except Exception as e:
            logger.error(f"Failed to handle attachment: {e}")
            # 실패 시 원본이라도 저장
            self.collected_attachments.append(data)

        return None

    def _handle_llm_token(self, parsed_event: dict):
        """LLM 토큰 이벤트 처리 (v2 프로토콜)"""
        text_chunk, node_id = self._extract_text_chunk_and_node(parsed_event)
        if not text_chunk:
            return
        self.has_stream_tokens = True
        self.has_primary_stream_tokens = True
        self._append_stream_text(text_chunk=text_chunk, node_id=node_id)

    def _handle_fallback_text_token(self, parsed_event: dict, *, event_type: str) -> None:
        # llm_token(primary) 경로가 이미 활성화되면 fallback 스냅샷 이벤트는 무시해 중복 누적을 막는다.
        if self.has_primary_stream_tokens:
            return
        text_chunk, node_id = self._extract_text_chunk_and_node(parsed_event)
        if not text_chunk:
            return
        self.has_stream_tokens = True
        if event_type in _SNAPSHOT_TEXT_STREAM_EVENT_TYPES:
            self._append_snapshot_stream_text(snapshot_text=text_chunk, node_id=node_id)
            return
        self._append_stream_text(text_chunk=text_chunk, node_id=node_id)

    def _handle_final_chunk(self, parsed_event: dict):
        """최종 청크 처리 (v2 프로토콜)"""
        text_chunk, node_id = self._extract_text_chunk_and_node(parsed_event)
        if not text_chunk:
            return

        # llm_token/content_chunk 등 텍스트 이벤트가 이미 수신된 경우 final_chunk는 스냅샷으로만 사용한다.
        if self.has_stream_tokens:
            if not self.full_ai_response or len(str(text_chunk)) >= len(str(self.full_ai_response)):
                self.full_ai_response = text_chunk
            return

        self.full_ai_response += text_chunk
        self._append_stream_text(text_chunk=text_chunk, node_id=node_id)

    @staticmethod
    def _extract_text_chunk_and_node(parsed_event: dict) -> tuple[str, str | None]:
        data = parsed_event.get("data", {}) or {}
        node_id = data.get("node_id")

        delta = data.get("delta")
        if isinstance(delta, dict):
            delta_type = str(delta.get("type") or "").strip().lower()
            if delta_type in ("", "text"):
                text_chunk = delta.get("text")
                if isinstance(text_chunk, str) and text_chunk:
                    return text_chunk, node_id
            delta_content = delta.get("content")
            if isinstance(delta_content, str) and delta_content:
                return delta_content, node_id
        elif isinstance(delta, str) and delta:
            return delta, node_id

        for key in ("content", "text", "token"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value, node_id

        content_value = data.get("content")
        if content_value not in (None, "", []):
            text_from_content = extract_text(content_value)
            if text_from_content:
                return text_from_content, node_id
        return "", node_id

    @staticmethod
    def _merge_snapshot_text(current_text: str, snapshot_text: str) -> tuple[str, str]:
        if not snapshot_text:
            return "", current_text
        if not current_text:
            return snapshot_text, snapshot_text
        if snapshot_text == current_text:
            return "", current_text
        if snapshot_text.startswith(current_text):
            return snapshot_text[len(current_text) :], snapshot_text
        if current_text.startswith(snapshot_text):
            return "", current_text
        return snapshot_text, current_text + snapshot_text

    def _ensure_node_stream(self, node_id: str) -> None:
        if node_id not in self.parallel_streams:
            self.parallel_streams[node_id] = ""
            if self.primary_stream_node is None:
                self.primary_stream_node = node_id
                logger.debug(f"[StreamHandler] Primary stream set to node: {node_id}")

    def _append_stream_text(self, *, text_chunk: str, node_id: str | None) -> None:
        if not text_chunk:
            return
        if node_id:
            self._ensure_node_stream(str(node_id))
            self.parallel_streams[str(node_id)] += text_chunk
            if str(node_id) == self.primary_stream_node:
                self._append_ui_response_stream(text_chunk)
            return
        self._append_ui_response_stream(text_chunk)

    def _append_snapshot_stream_text(self, *, snapshot_text: str, node_id: str | None) -> None:
        if not snapshot_text:
            return
        if node_id:
            node_key = str(node_id)
            self._ensure_node_stream(node_key)
            current_node_text = self.parallel_streams.get(node_key, "")
            delta_text, merged_node_text = self._merge_snapshot_text(current_node_text, snapshot_text)
            self.parallel_streams[node_key] = merged_node_text
            if node_key == self.primary_stream_node and delta_text:
                self._append_ui_response_stream(delta_text)
            return
        _delta_text, merged_ui_text = self._merge_snapshot_text(self.ui_response_stream, snapshot_text)
        self.ui_response_stream = merged_ui_text

    def _handle_pipeline_end(self, parsed_event: dict) -> dict:
        """파이프라인 종료 처리"""
        return self._handle_terminal_event(parsed_event, event_name="pipeline_end", interrupted=False)

    def _handle_pipeline_interrupted(self, parsed_event: dict) -> dict:
        """파이프라인 중단 처리 - pipeline_end와 유사하나 중단 상태 포함"""
        return self._handle_terminal_event(parsed_event, event_name="pipeline_interrupted", interrupted=True)

    def _handle_terminal_event(self, parsed_event: dict, *, event_name: str, interrupted: bool) -> dict:
        terminal_phase_started = time.perf_counter()
        self.last_terminal_event_name = event_name
        self.last_terminal_event_monotonic = terminal_phase_started
        logger.info("[StreamHandler] _handle_%s called", event_name)
        data = extract_event_payload(parsed_event)
        raw_reason = data.get("reason") if interrupted else None
        reason = str(raw_reason or "unknown") if interrupted else None
        if interrupted:
            logger.info("[StreamHandler] interrupted data keys: %s, reason: %s", data.keys() if data else "None", reason)
        else:
            logger.info("[StreamHandler] data keys: %s", data.keys() if data else "None")

        phase_started = terminal_phase_started
        terminal_phase_durations_ms: dict[str, int] = {}

        incoming_metadata = data.get("metadata") or {}
        canonical_transcript_pre_normalized = False
        if isinstance(incoming_metadata, dict):
            incoming_metadata = clone_json_value(incoming_metadata)
            if isinstance(incoming_metadata.get("canonical_turn_transcript"), list):
                normalized_canonical_turn_transcript = normalize_canonical_turn_transcript(
                    incoming_metadata.get("canonical_turn_transcript")
                )
                canonical_transcript_pre_normalized = True
                if normalized_canonical_turn_transcript:
                    incoming_metadata["canonical_turn_transcript"] = normalized_canonical_turn_transcript
                else:
                    incoming_metadata.pop("canonical_turn_transcript", None)
        else:
            incoming_metadata = {}
        if incoming_metadata:
            self.metadata.update(incoming_metadata)
        terminal_phase_durations_ms["metadata_ingest"] = int((time.perf_counter() - phase_started) * 1000)

        phase_started = time.perf_counter()
        self._merge_trace_ids_into_metadata(data)
        self._commit_pending_stream_text_snapshot(close_segment=True, event=event_name)
        self._finalize_cognitive_segments_metadata()
        terminal_phase_durations_ms["stream_snapshot_finalize"] = int((time.perf_counter() - phase_started) * 1000)

        phase_started = time.perf_counter()
        self.metadata = dedupe_transcript_authoritative_metadata(
            self.metadata,
            keep_runtime_root_keys=True,
        )
        self._merge_trace_ids_into_metadata(data)
        if not canonical_transcript_pre_normalized and isinstance(self.metadata.get("canonical_turn_transcript"), list):
            normalized_canonical_turn_transcript = normalize_canonical_turn_transcript(
                self.metadata.get("canonical_turn_transcript")
            )
            if normalized_canonical_turn_transcript:
                self.metadata["canonical_turn_transcript"] = normalized_canonical_turn_transcript
            else:
                self.metadata.pop("canonical_turn_transcript", None)
        terminal_phase_durations_ms["metadata_dedupe"] = int((time.perf_counter() - phase_started) * 1000)

        # final_response 추출
        phase_started = time.perf_counter()
        pipeline_final_response = data.get("final_response")
        persistable_processors = clone_json_value(resolve_persistable_processors(data, dict_only=True))
        persistable_output = persistable_processors[-1].get("output") if persistable_processors else None
        normalized_output = self._resolve_terminal_final_output(
            pipeline_final_response=pipeline_final_response,
            persistable_output=persistable_output,
            event_name=event_name,
        )
        post_tool_diagnostics = self._build_post_tool_finalization_diagnostics(
            data=data,
            final_response=normalized_output,
            event_name=event_name,
        )
        if (
            event_name == "pipeline_end"
            and post_tool_diagnostics.get("assistant_tail_source") in {"post_tool", "post_tool_stream", "terminal_final_response"}
            and not post_tool_diagnostics.get("terminal_blocked_reason")
        ):
            post_tool_stream_tail = post_tool_diagnostics.get("post_tool_assistant_tail")
            if not self._is_empty_ucf(post_tool_stream_tail):
                normalized_output = clone_json_value(post_tool_stream_tail)
                post_tool_diagnostics["final_response_text_len"] = len(extract_text(normalized_output).strip())
        if (
            event_name == "pipeline_end"
            and not post_tool_diagnostics.get("terminal_blocked_reason")
            and persistable_processors
            and not self._is_empty_ucf(normalized_output)
        ):
            last_processor = persistable_processors[-1]
            if isinstance(last_processor, dict) and self._is_empty_ucf(last_processor.get("output")):
                last_processor["output"] = clone_json_value(normalized_output)
        logger.info(
            "[StreamHandler] terminal_finalization_diagnostics has_tool_activity=%s resolved_tool_rows_count=%s has_canonical_turn_transcript=%s final_response_source=%s final_response_text_len=%s post_tool_assistant_tail_len=%s continuation_retry_count=%s open_tool_call_ids=%s execution_id=%s turn_id=%s openai_response_id=%s response_status=%s provider_response_terminal=%s terminal_blocked_reason=%s last_tool_row_index=%s assistant_tail_source=%s was_pipeline_end_downgraded=%s live_tool_activity_observed=%s last_tool_event_stream_len=%s post_tool_stream_tail_len=%s",
            post_tool_diagnostics.get("has_tool_activity"),
            post_tool_diagnostics.get("resolved_tool_rows_count"),
            post_tool_diagnostics.get("has_canonical_turn_transcript"),
            post_tool_diagnostics.get("final_response_source"),
            post_tool_diagnostics.get("final_response_text_len"),
            post_tool_diagnostics.get("post_tool_assistant_tail_len"),
            post_tool_diagnostics.get("continuation_retry_count"),
            post_tool_diagnostics.get("open_tool_call_ids"),
            post_tool_diagnostics.get("execution_id"),
            post_tool_diagnostics.get("turn_id"),
            post_tool_diagnostics.get("openai_response_id"),
            post_tool_diagnostics.get("response_status"),
            post_tool_diagnostics.get("provider_response_terminal"),
            post_tool_diagnostics.get("terminal_blocked_reason"),
            post_tool_diagnostics.get("last_tool_row_index"),
            post_tool_diagnostics.get("assistant_tail_source"),
            post_tool_diagnostics.get("was_pipeline_end_downgraded"),
            post_tool_diagnostics.get("live_tool_activity_observed"),
            post_tool_diagnostics.get("last_tool_event_stream_len"),
            post_tool_diagnostics.get("post_tool_stream_tail_len"),
        )
        terminal_blocked_reason = post_tool_diagnostics.get("terminal_blocked_reason")
        if event_name == "pipeline_end" and terminal_blocked_reason:
            post_tool_diagnostics["was_pipeline_end_downgraded"] = True
            stream_error_reason = stream_error_reason_for_terminal_block(str(terminal_blocked_reason))
            visible_partial_output = (
                normalized_output
                if not self._is_empty_ucf(normalized_output)
                else self.ui_response_stream
            )
            stream_error = self._build_terminal_finalization_stream_error(
                post_tool_diagnostics,
                reason=stream_error_reason,
                partial_output=visible_partial_output,
            )
            self.metadata["stream_error"] = stream_error
            self.metadata["interrupted"] = True
            self.metadata["interrupt_reason"] = stream_error_reason
            logger.warning(
                "[StreamHandler] %s: forcing pipeline_interrupted reason=%s diagnostics=%s",
                terminal_blocked_reason,
                stream_error_reason,
                post_tool_diagnostics,
            )
            event_name = "pipeline_interrupted"
            interrupted = True
            reason = stream_error_reason
            self.last_terminal_event_name = event_name
            # Completed persistence must be blocked, but visible stream progress is evidence.
            # Do not erase self.ui_response_stream here: the frontend and interrupted
            # persistence path need the already-observed partial output to remain visible.
            normalized_output = ""
            self.full_ai_response = ""
            for processor in persistable_processors:
                if not isinstance(processor, dict):
                    continue
                processor["output"] = ""
                processor_metadata = processor.get("metadata")
                if not isinstance(processor_metadata, dict):
                    processor_metadata = {}
                processor_metadata["stream_error"] = clone_json_value(stream_error)
                processor_metadata["interrupted"] = True
                processor_metadata["interrupt_reason"] = stream_error_reason
                processor["metadata"] = processor_metadata

        response_status = post_tool_diagnostics.get("response_status")
        partial_terminal_reason = provider_response_partial_terminal_reason(response_status)
        if event_name == "pipeline_end" and not terminal_blocked_reason and partial_terminal_reason:
            # Provider ``incomplete`` is lifecycle-terminal but not successful
            # completion. Preserve the partial canonical output/citations and
            # processor payload, while preventing a durable/UI completed claim.
            event_name = "pipeline_interrupted"
            interrupted = True
            reason = partial_terminal_reason
            self.last_terminal_event_name = event_name
            self.metadata["interrupted"] = True
            self.metadata["interrupt_reason"] = partial_terminal_reason
            self.metadata["provider_terminal_classification"] = "partial"
            post_tool_diagnostics["provider_terminal_classification"] = "partial"
            logger.warning(
                "[StreamHandler] provider terminal response is partial: forcing "
                "pipeline_interrupted response_status=%s incomplete_details=%s",
                response_status,
                self.metadata.get("incomplete_details"),
            )
        self.full_ai_response = clone_json_value(normalized_output)
        prefer_terminal_snapshot = (
            event_name == "pipeline_end"
            and (
                (
                    isinstance(self.metadata.get("canonical_turn_transcript"), list)
                    and bool(self.metadata.get("canonical_turn_transcript"))
                )
                or post_tool_diagnostics.get("assistant_tail_source") in {
                    "post_tool_stream",
                    "terminal_final_response",
                }
                or (
                    post_tool_diagnostics.get("assistant_tail_source") == "post_tool"
                    and int(post_tool_diagnostics.get("resolved_tool_rows_count") or 0) > 0
                )
            )
        )
        self.ui_response_stream = self._resolve_terminal_ui_stream(
            normalized_output,
            prefer_terminal_snapshot=prefer_terminal_snapshot,
        )
        terminal_phase_durations_ms["final_output_resolve"] = int((time.perf_counter() - phase_started) * 1000)
        if interrupted:
            logger.info("[Interrupted] Final response text length: %s chars", len(self.ui_response_stream))
        else:
            logger.info("Final response text length: %s chars", len(self.ui_response_stream))

        phase_started = time.perf_counter()
        payload = {
            "event": event_name,
            "final_response": clone_json_value(self.full_ai_response),
            "ui_stream": self.ui_response_stream,
            "attachments": clone_json_value(self.collected_attachments),
            "metadata": clone_json_value(self.metadata),
            "pipeline_state": clone_json_value(data.get("pipeline_state", {})),
        }
        if interrupted:
            payload["interrupted"] = True
            self._apply_interrupted_terminal_contract(
                payload=payload,
                data=data,
                reason=reason,
                has_renderable_progress=not self._is_empty_ucf(self.full_ai_response)
                or bool(str(self.ui_response_stream or "").strip()),
            )
        # Persistence revalidates the signed Graph wait against the canonical
        # envelope identities. Preserve them; never infer them from metadata.
        for key in ("execution_id", "turn_id", "assistant_boundary_id"):
            value = data.get(key)
            if value not in (None, ""):
                payload[key] = clone_json_value(value)
        set_persistable_processors(payload, persistable_processors)
        terminal_phase_durations_ms["payload_clone"] = int((time.perf_counter() - phase_started) * 1000)

        terminal_total_duration_ms = int((time.perf_counter() - terminal_phase_started) * 1000)
        if terminal_total_duration_ms >= 100 or any(value >= 50 for value in terminal_phase_durations_ms.values()):
            logger.info(
                "[StreamHandler] terminal path event=%s total_ms=%d phases_ms=%s",
                event_name,
                terminal_total_duration_ms,
                terminal_phase_durations_ms,
            )
        return payload

    @staticmethod
    def _normalize_interrupted_reason_value(value: Any) -> str:
        return str(value or "").strip().lower()

    @classmethod
    def _is_generic_interrupted_reason(cls, value: Any) -> bool:
        return cls._normalize_interrupted_reason_value(value) in _INTERRUPTED_GENERIC_REASONS

    @staticmethod
    def _read_interrupted_error_info_reason(data: dict[str, Any]) -> str | None:
        error_info = data.get("error_info")
        if not isinstance(error_info, dict):
            return None
        for key in ("reason", "normalized_reason", "code", "error_code"):
            value = error_info.get(key)
            if value not in (None, ""):
                return str(value)
        return None

    @staticmethod
    def _resolve_interrupted_stream_error(
        *,
        data: dict[str, Any],
        metadata: dict[str, Any],
    ) -> dict[str, Any] | None:
        direct_stream_error = data.get("stream_error")
        if isinstance(direct_stream_error, dict):
            return clone_json_value(direct_stream_error)

        metadata_stream_error = metadata.get("stream_error")
        if isinstance(metadata_stream_error, dict):
            return clone_json_value(metadata_stream_error)

        error_info = data.get("error_info")
        if isinstance(error_info, dict):
            error_info_stream_error = error_info.get("stream_error")
            if isinstance(error_info_stream_error, dict):
                return clone_json_value(error_info_stream_error)
        return None

    @staticmethod
    def _copy_interrupted_present_root_fields(
        *,
        payload: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        for key in _INTERRUPTED_CANONICAL_ROOT_KEYS:
            if key not in data:
                continue
            value = data.get(key)
            if value in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
                continue
            cloned_value = clone_json_value(value)
            if key == "error_info" and isinstance(cloned_value, dict):
                cloned_value.pop("stream_error", None)
                cloned_value.pop("error_traceback", None)
                if not cloned_value:
                    continue
            payload[key] = cloned_value

    @staticmethod
    def _hoist_interrupted_diagnostics(
        *,
        payload: dict[str, Any],
        data: dict[str, Any],
        metadata: dict[str, Any],
        stream_error: dict[str, Any] | None,
    ) -> None:
        termination = stream_error.get("processor_termination") if isinstance(stream_error, dict) else None
        summary_terminal = (
            isinstance(termination, dict)
            and termination.get("termination_class") == "compaction_summary_failed"
            and termination.get("termination_owner") == "execution_pipeline"
            and termination.get("current_runtime") is True
            and termination.get("recoverable") is False
        )
        not_sent = isinstance(stream_error, dict) and stream_error.get("transport_failure_reason") == "request_byte_budget_exceeded"
        for key in _INTERRUPTED_DIAGNOSTIC_KEYS:
            if not_sent and key in {"openai_response_id", "response_status"}:
                payload.pop(key, None)
                continue
            if summary_terminal and key in {"openai_response_id", "response_status"}:
                # The summary is a separate provider request. Cumulative metadata
                # may still name the successful tool turn preceding compaction.
                value = stream_error.get(key)
                if value in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
                    payload.pop(key, None)
                else:
                    payload[key] = clone_json_value(value)
                continue
            if payload.get(key) not in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
                continue
            candidates = (
                data.get(key),
                metadata.get(key),
                stream_error.get(key) if isinstance(stream_error, dict) else None,
            )
            for candidate in candidates:
                if candidate in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
                    continue
                payload[key] = clone_json_value(candidate)
                break

    def _resolve_interrupted_terminal_reason(
        self,
        *,
        data: dict[str, Any],
        reason: str | None,
        stream_error: dict[str, Any] | None,
        has_renderable_progress: bool,
    ) -> str:
        error_info_reason = self._read_interrupted_error_info_reason(data)
        if self._is_generic_interrupted_reason(reason) and error_info_reason:
            return error_info_reason
        if self._is_generic_interrupted_reason(reason) and isinstance(stream_error, dict) and stream_error:
            return derive_interrupted_reason_from_stream_error(
                stream_error,
                has_renderable_progress=has_renderable_progress,
            )
        return str(reason or "unknown")

    def _apply_interrupted_terminal_contract(
        self,
        *,
        payload: dict[str, Any],
        data: dict[str, Any],
        reason: str | None,
        has_renderable_progress: bool,
    ) -> None:
        """Preserve canonical interruption diagnostics through terminal normalization.

        StreamHandler is a projection boundary: it may normalize final content, but it
        must not strip the reason policy, source diagnostics, or provider stream error
        that upstream event builders already attached to ``pipeline_interrupted``.
        """

        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        self._copy_interrupted_present_root_fields(payload=payload, data=data)

        stream_error = self._resolve_interrupted_stream_error(data=data, metadata=metadata)

        resolved_reason = self._resolve_interrupted_terminal_reason(
            data=data,
            reason=payload.get("reason") or reason,
            stream_error=stream_error,
            has_renderable_progress=has_renderable_progress,
        )
        payload["reason"] = resolved_reason or "unknown"

        raw_policy = payload.get("reason_policy")
        existing_policy = clone_json_value(raw_policy) if isinstance(raw_policy, dict) else {}
        computed_policy = resolve_interrupted_reason_policy(
            interrupt_mode=str(data.get("interrupt_mode") or "cancel"),
            event_reason=payload["reason"],
            has_renderable_progress=has_renderable_progress,
            stream_error=stream_error,
        )
        reason_policy: dict[str, Any] = {
            **computed_policy,
            **existing_policy,
        }
        payload["reason_policy"] = reason_policy
        if payload.get("reason_category") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["reason_category"] = reason_policy.get("category")
        if payload.get("should_persist_interrupted") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["should_persist_interrupted"] = bool(reason_policy.get("should_persist_backend"))

        if payload.get("title") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["title"] = reason_policy.get("ui_title") or "Pipeline interrupted"
        if payload.get("interrupted_badge") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["interrupted_badge"] = reason_policy.get("ui_badge")
        if payload.get("interrupted_message") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["interrupted_message"] = reason_policy.get("ui_message")
        if payload.get("interrupted_severity") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["interrupted_severity"] = reason_policy.get("ux_severity")
        if payload.get("interrupted_user_action") in _MISSING_INTERRUPTED_DIAGNOSTIC_VALUES:
            payload["interrupted_user_action"] = reason_policy.get("user_action")

        self._hoist_interrupted_diagnostics(
            payload=payload,
            data=data,
            metadata=metadata,
            stream_error=stream_error,
        )

    def _normalize_content(self, value: Any) -> UniversalContent:
        """Convert processor outputs to canonical UCF."""

        if isinstance(value, dict):
            for key in ("content", "text", "output", "result", "message"):
                candidate = value.get(key)
                if candidate not in (None, "", []):
                    return ensure_ucf(candidate)
        return ensure_ucf(value)

    def _resolve_terminal_final_output(
        self,
        *,
        pipeline_final_response: Any,
        persistable_output: Any,
        event_name: str,
    ) -> UniversalContent:
        canonical_transcript = self.metadata.get("canonical_turn_transcript")
        has_authoritative_terminal_transcript = (
            event_name == "pipeline_end"
            and isinstance(canonical_transcript, list)
            and bool(canonical_transcript)
        )
        terminal_canonical_candidate: UniversalContent = ""
        if has_authoritative_terminal_transcript:
            canonical_fallback_content = (
                pipeline_final_response
                if pipeline_final_response not in (None, "", [])
                else persistable_output
            )
            resolved_terminal_canonical = resolve_terminal_final_response_from_canonical_turn_transcript(
                canonical_turn_transcript=canonical_transcript,
                fallback_content=canonical_fallback_content,
            )
            if resolved_terminal_canonical not in (None, "", []):
                terminal_canonical_candidate = self._normalize_content(resolved_terminal_canonical)

        pipeline_candidate = (
            self._normalize_content(pipeline_final_response)
            if pipeline_final_response not in (None, "")
            else ""
        )
        ui_stream_candidate = (
            self._normalize_content(self.ui_response_stream)
            if isinstance(self.ui_response_stream, str) and self.ui_response_stream.strip()
            else ""
        )
        stream_snapshot_candidate = (
            self._normalize_content(self.full_ai_response)
            if self.full_ai_response not in (None, "", [])
            else ""
        )
        current_turn_structured_candidate = pipeline_candidate
        current_turn_structured_source = "pipeline_final_response"
        if (
            self.has_stream_tokens
            and not has_authoritative_terminal_transcript
            and not self._is_empty_ucf(ui_stream_candidate)
        ):
            current_text = extract_text(current_turn_structured_candidate).strip()
            streamed_text = extract_text(ui_stream_candidate).strip()
            if len(streamed_text) > len(current_text):
                current_turn_structured_candidate = ui_stream_candidate
                current_turn_structured_source = "ui_stream_reconcile"
        if self._is_empty_ucf(current_turn_structured_candidate) and not self._is_empty_ucf(ui_stream_candidate):
            current_turn_structured_candidate = ui_stream_candidate
            current_turn_structured_source = "ui_response_stream"
        if self._is_empty_ucf(current_turn_structured_candidate) and not self._is_empty_ucf(stream_snapshot_candidate):
            current_turn_structured_candidate = stream_snapshot_candidate
            current_turn_structured_source = "stream_snapshot"

        cognitive_segments_candidate = materialize_stream_content_from_metadata(
            self.metadata,
            fallback_content="",
        )
        persistable_candidate = (
            self._normalize_content(persistable_output)
            if persistable_output not in (None, "")
            else ""
        )
        synthetic_fallback_candidate = persistable_candidate
        synthetic_fallback_source = "persistable_output"

        if has_authoritative_terminal_transcript and self._is_empty_ucf(terminal_canonical_candidate):
            current_turn_structured_candidate = ""
            cognitive_segments_candidate = ""
            if synthetic_fallback_source == "persistable_output" and not self._has_non_text_parts(synthetic_fallback_candidate):
                synthetic_fallback_candidate = ""

        ladder = [
            ("canonical_transcript", "terminal_canonical_tail", terminal_canonical_candidate),
            ("current_turn_structured_content", current_turn_structured_source, current_turn_structured_candidate),
            ("cognitive_segments", "segments_stream", cognitive_segments_candidate),
            ("synthetic_fallback", synthetic_fallback_source, synthetic_fallback_candidate),
        ]

        chosen_rung = "empty"
        chosen_source = "empty"
        normalized_output: UniversalContent = ""
        for rung, source, candidate in ladder:
            if self._is_empty_ucf(candidate):
                continue
            chosen_rung = rung
            chosen_source = source
            normalized_output = candidate
            record_fallback_ladder_hit(
                "stream_handler.resolve_terminal_final_output",
                rung,
                detail=source,
            )
            break

        logger.info(
            "[StreamHandler] %s final_response source=%s rung=%s",
            event_name,
            chosen_source,
            chosen_rung,
        )
        self._last_terminal_final_response_source = chosen_source
        self._last_terminal_final_response_rung = chosen_rung
        return normalized_output

    def _resolve_terminal_ui_stream(
        self,
        normalized_output: UniversalContent,
        *,
        prefer_terminal_snapshot: bool = False,
    ) -> str:
        resolved_text = extract_text(normalized_output)
        streamed_text = self.ui_response_stream if isinstance(self.ui_response_stream, str) else ""
        if not streamed_text.strip():
            return resolved_text
        if prefer_terminal_snapshot:
            return resolved_text
        if not resolved_text.strip():
            return streamed_text
        if self.has_stream_tokens and len(streamed_text.strip()) >= len(resolved_text.strip()):
            return streamed_text
        return resolved_text

    def _merge_trace_ids_into_metadata(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        execution_id = data.get("execution_id")
        turn_id = data.get("turn_id")
        if execution_id not in (None, ""):
            self.metadata.setdefault("execution_id", str(execution_id))
        if turn_id not in (None, ""):
            self.metadata.setdefault("turn_id", str(turn_id))

    def _finalize_cognitive_segments_metadata(self) -> None:
        log_entries = self.cognitive_segments_log if self.cognitive_segments_log else None
        fallback_segments = self.metadata.get(COGNITIVE_SEGMENTS_KEY)

        metadata = with_materialized_cognitive_segments(
            self.metadata,
            log_entries=log_entries,
            fallback_segments=fallback_segments,
            copy_metadata=False,
        )
        # This append log contains cumulative whole-turn snapshots and grows
        # O(turn^2). It is an in-process recovery aid, not terminal transport.
        # Preserve the materialized latest segments but do not clone the raw log
        # into pipeline_end/pipeline_interrupted payloads and journal rows.
        metadata.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)
        self.metadata = metadata
        materialized_segments = metadata.get(COGNITIVE_SEGMENTS_KEY)
        if isinstance(materialized_segments, list) and materialized_segments:
            self.last_cognitive_segments = clone_json_value(materialized_segments)

    @staticmethod
    def _is_empty_ucf(content: UniversalContent) -> bool:
        if content in (None, ""):
            return True
        if isinstance(content, str):
            return not content.strip()
        if isinstance(content, list):
            if not content:
                return True
            # 텍스트가 비어있어도 이미지/첨부 파트가 있으면 비어있지 않다고 간주
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") in {"image_url", "image", "attachment", "file"}:
                        return False
                    text = part.get("text")
                    if isinstance(text, str) and text.strip():
                        return False
                elif isinstance(part, str) and part.strip():
                    return False
            return True
        return False

    def _has_non_text_parts(self, content: UniversalContent) -> bool:
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") not in (None, "text"):
                    return True
        return False
