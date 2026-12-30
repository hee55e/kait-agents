from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

_EVENT_WRAPPER_KEYS = {"event", "type", "data", "id", "retry"}
_VOLATILE_SEGMENT_FIELDS = {
    "timestamp",
    "created_at",
    "updated_at",
    "observed_at",
    "received_at",
}
_SEGMENT_ID_KEYS = ("segment_id", "id", "tool_call_id", "call_id", "processor_id", "name")


def normalize_stream_event(raw_event: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """SSE wrapper를 event/payload 형태로 정규화한다."""
    if not isinstance(raw_event, Mapping):
        return "", {}

    event_name = str(raw_event.get("event") or raw_event.get("type") or "")
    payload: dict[str, Any] = {}

    raw_data = raw_event.get("data")
    if isinstance(raw_data, Mapping):
        payload.update(raw_data)

    for key, value in raw_event.items():
        if key in _EVENT_WRAPPER_KEYS:
            continue
        payload[key] = value

    return event_name, payload


def looks_like_diff(text: str) -> bool:
    """diff 텍스트로 보이는지 판별한다."""
    if not text or not isinstance(text, str):
        return False

    stripped = text.lstrip()
    if stripped.startswith("diff --git "):
        return True

    lines = stripped.splitlines()
    has_from = any(line.startswith("--- ") for line in lines)
    has_to = any(line.startswith("+++ ") for line in lines)
    has_hunk = any(line.startswith("@@") for line in lines)
    return has_from and has_to and has_hunk


@dataclass(frozen=True)
class ProjectedSegment:
    key: str
    segment: dict[str, Any]
    is_update: bool


class SegmentProjector:
    """
    cognitive_segments_update 스냅샷을 변경분으로 투영한다.

    동일 세그먼트라도 timestamp 같은 휘발성 필드는 무시한다.
    """

    def __init__(self) -> None:
        self._cache: dict[str, Any] = {}

    def project(self, segments: list[dict[str, Any]] | None) -> list[ProjectedSegment]:
        if not segments:
            return []

        projected: list[ProjectedSegment] = []
        for index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                continue
            key = self._segment_key(segment, index)
            canonical = self._canonicalize(segment)

            previous = self._cache.get(key)
            if previous == canonical:
                continue

            self._cache[key] = canonical
            projected.append(ProjectedSegment(key=key, segment=segment, is_update=previous is not None))

        return projected

    def _segment_key(self, segment: dict[str, Any], index: int) -> str:
        for candidate_key in _SEGMENT_ID_KEYS:
            value = segment.get(candidate_key)
            if value:
                return str(value)
        segment_type = str(segment.get("type") or "unknown")
        return f"{segment_type}:{index}"

    def _canonicalize(self, value: Any) -> Any:
        if isinstance(value, dict):
            normalized: dict[str, Any] = {}
            for key, item in value.items():
                if key in _VOLATILE_SEGMENT_FIELDS:
                    continue
                normalized[key] = self._canonicalize(item)
            return normalized
        if isinstance(value, list):
            return [self._canonicalize(item) for item in value]
        return value


@dataclass(frozen=True)
class StreamFinalizeResult:
    final_text: str
    rendered_content: bool
    session_id: str | None = None


class ChatSegmentStream:
    """SSE 이벤트를 CLI 출력 블록으로 렌더링한다."""

    def __init__(self, output: Any, *, ai_name: str) -> None:
        self.output = output
        self.ai_name = ai_name
        self._projector = SegmentProjector()
        self._token_fragments: list[str] = []
        self._latest_segments: list[dict[str, Any]] = []
        self._final_response_text: str | None = None
        self._rendered_content = False
        self._session_id: str | None = None
        self._live_streaming = False

    def consume(self, raw_event: Mapping[str, Any] | None) -> None:
        event_name, payload = normalize_stream_event(raw_event)
        if not event_name:
            return

        if event_name == "session_initialized":
            session_id = payload.get("session_id")
            if session_id:
                self._session_id = str(session_id)
            return

        if event_name == "llm_token":
            self._consume_llm_token(payload)
            return

        if event_name == "cognitive_segments_update":
            self._consume_segments(payload.get("segments") or payload.get("cognitiveSegments"))
            return

        if event_name == "tool_call":
            self._flush_live_stream()
            self._render_tool_call(payload)
            return

        if event_name == "tool_result":
            self._flush_live_stream()
            self._render_tool_result(payload)
            return

        if event_name == "pipeline_complete":
            self._consume_pipeline_complete(payload)
            return

        if event_name in {"error", "pipeline_error", "processor_error"}:
            self._flush_live_stream()
            message = payload.get("message") or payload.get("error") or "Unknown error"
            self.output.error(str(message))

    def finalize(self) -> StreamFinalizeResult:
        self._flush_live_stream()
        final_text = self._resolve_final_text()

        if final_text and not self._rendered_content:
            if looks_like_diff(final_text):
                self.output.diff_block(final_text, title=self.ai_name, symbol=self.output.SYM_AI)
            else:
                self.output.markdown_block(final_text, title=self.ai_name, symbol=self.output.SYM_AI)
            self._rendered_content = True

        return StreamFinalizeResult(
            final_text=final_text,
            rendered_content=self._rendered_content,
            session_id=self._session_id,
        )

    def _consume_llm_token(self, payload: dict[str, Any]) -> None:
        token = ""
        delta = payload.get("delta")
        if isinstance(delta, Mapping):
            token = str(delta.get("text") or "")
        if not token:
            token = str(payload.get("token") or payload.get("text") or "")
        if token:
            self._token_fragments.append(token)
            if hasattr(self.output, "stream_append"):
                self.output.stream_append(token, title=self.ai_name, symbol=self.output.SYM_AI)
                self._live_streaming = True
                self._rendered_content = True

    def _consume_segments(self, segments: Any) -> None:
        if not isinstance(segments, list):
            return

        normalized_segments = [segment for segment in segments if isinstance(segment, dict)]
        self._latest_segments = normalized_segments
        for projected in self._projector.project(normalized_segments):
            self._render_segment(projected.segment, is_update=projected.is_update)

    def _consume_pipeline_complete(self, payload: dict[str, Any]) -> None:
        session_id = payload.get("session_id")
        if session_id:
            self._session_id = str(session_id)

        final_response = payload.get("final_response")
        final_text = self._extract_text(final_response)
        if final_text:
            self._final_response_text = final_text

        self._flush_live_stream()
        metadata = payload.get("metadata")
        if isinstance(metadata, Mapping):
            self._consume_segments(metadata.get("cognitiveSegments") or metadata.get("segments"))
        self._consume_segments(payload.get("cognitiveSegments") or payload.get("segments"))

    def _render_segment(self, segment: dict[str, Any], *, is_update: bool) -> None:
        segment_type = str(segment.get("type") or "unknown").lower()
        content = segment.get("content")

        if segment_type == "content" and isinstance(content, str) and content.strip():
            self._flush_live_stream()
            if looks_like_diff(content):
                self.output.diff_block(content, title=self.ai_name, symbol=self.output.SYM_AI)
            else:
                self.output.markdown_block(content, title=self.ai_name, symbol=self.output.SYM_AI)
            self._rendered_content = True
            return

        if segment_type in {"tool_call", "native_tool_call"}:
            self._flush_live_stream()
            tool_name = segment.get("tool_name") or segment.get("name") or "tool"
            status = segment.get("status") or ("updated" if is_update else "running")
            self.output.segment_card(
                title="Tool Call",
                body=f"`{tool_name}` · {status}",
                symbol=self.output.SYM_TOOL,
            )
            return

        if segment_type in {"tool_output", "native_tool_result", "api_response", "script_result"}:
            self._flush_live_stream()
            data = content if content is not None else segment.get("result") or segment
            self.output.data_block(data, title="Tool Output", symbol=self.output.SYM_TOOL)
            return

        if segment_type == "error":
            self._flush_live_stream()
            message = self._extract_text(content) or str(segment.get("message") or "Unknown error")
            self.output.error(message)
            return

        if content is not None and segment_type not in {"thinking", "processor_start", "processor_status"}:
            self._flush_live_stream()
            self.output.data_block(segment, title=f"Segment:{segment_type}", symbol=self.output.SYM_WARN)

    def _render_tool_call(self, payload: dict[str, Any]) -> None:
        self._flush_live_stream()
        tool_name = payload.get("tool_name") or "tool"
        args = payload.get("arguments")
        body = f"`{tool_name}` 호출"
        if args:
            body += f"\nargs: {args}"
        self.output.segment_card(title="Tool Call", body=body, symbol=self.output.SYM_TOOL)

    def _render_tool_result(self, payload: dict[str, Any]) -> None:
        self._flush_live_stream()
        result = payload.get("result", payload)
        self.output.data_block(result, title="Tool Result", symbol=self.output.SYM_TOOL)

    def _flush_live_stream(self) -> None:
        if not self._live_streaming:
            return
        if hasattr(self.output, "stream_end"):
            self.output.stream_end()
        self._live_streaming = False

    def _resolve_final_text(self) -> str:
        if self._final_response_text:
            return self._final_response_text

        segment_text_parts: list[str] = []
        for segment in self._latest_segments:
            if str(segment.get("type") or "").lower() != "content":
                continue
            content = self._extract_text(segment.get("content"))
            if content:
                segment_text_parts.append(content)
        if segment_text_parts:
            return "\n\n".join(segment_text_parts)

        return "".join(self._token_fragments)

    def _extract_text(self, value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, Mapping):
            text_value = value.get("text")
            if isinstance(text_value, str):
                return text_value
        return ""
