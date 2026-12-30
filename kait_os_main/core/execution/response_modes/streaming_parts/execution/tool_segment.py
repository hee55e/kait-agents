"""Tool-call segment lifecycle helpers for StreamingHandler."""

from __future__ import annotations

import copy
import logging
from typing import Any

from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.common.timestamps import utc_now_iso

from ..core.constants import _SEGMENT_NATIVE_TOOL_CALL, _SEGMENT_TOOL_CALL

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")

_TOOL_RESULT_PROJECTION_MARKER_FIELDS = (
    "stream_payload_sanitized",
    "stream_projection_full_result_ssot",
    "stream_payload_policy",
    "tool_result_budget",
)

_SHELL_BACKGROUND_STATUS_TOOL_NAMES = frozenset({"shell", "shell.status", "shell.logs", "command_status", "read_terminal"})
_SHELL_BACKGROUND_STATUS_ACTIONS = frozenset({"status", "logs"})


def _shell_background_command_segment_key(tool_name: Any, tool_args: Any = None, result: Any = None) -> str | None:
    """Coalesce shell background status/log refreshes by command_id.

    Status/log polling is a task-state refresh, not a distinct user-visible tool
    artifact each time it runs.  The latest call/result should update the same
    live segment keyed by the durable command_id.
    """
    normalized_tool = str(tool_name or "").strip().lower()
    if normalized_tool not in _SHELL_BACKGROUND_STATUS_TOOL_NAMES:
        return None
    args = tool_args if isinstance(tool_args, dict) else {}
    payload = result if isinstance(result, dict) else {}
    action = str(args.get("action") or payload.get("action") or "").strip().lower()
    if normalized_tool == "command_status":
        action = action or "status"
    elif normalized_tool == "read_terminal":
        action = action or "logs"
    if action not in _SHELL_BACKGROUND_STATUS_ACTIONS:
        return None
    command_id = str(args.get("command_id") or payload.get("command_id") or "").strip()
    if not command_id:
        return None
    return f"shell-background-command:{command_id}"


class StreamingToolSegmentMixin:
    def _register_tool_segment(
        self,
        tool_call_id: str | None,
        segment: dict[str, Any],
        iteration: int | None = None,
        *,
        segment_key: str | None = None,
    ):
        """Register tool segment with iteration-aware key or explicit task key."""
        if segment_key:
            self._tool_segment_index[segment_key] = segment
            return
        if not tool_call_id:
            return

        if iteration is not None:
            unique_key = f"{tool_call_id}__iter{iteration}"
            self._tool_segment_index[unique_key] = segment
            # Also alias the bare call id. Lookup already falls back to it when the
            # iteration-scoped key misses, but that fallback could never hit while
            # registration wrote the iteration key alone: a tool_call recorded at
            # iteration N and a tool_result delivered at iteration M matched on
            # neither key, so the result was orphaned into an empty fallback
            # segment that carries no tool_name/tool_args. Reuse of a *completed*
            # segment stays impossible — `_find_or_create_tool_call_segment`
            # creates a fresh segment whenever the located one already has a
            # result — so this alias only reunites a result with its own call.
            self._tool_segment_index[tool_call_id] = segment
            return

        self._tool_segment_index[tool_call_id] = segment

    def _record_tool_call_segment(
        self,
        *,
        tool_call_id: str | None,
        tool_name: str | None,
        tool_args: Any,
        provider: str | None,
        step: int,
        processor_name: str | None,
        metadata: dict[str, Any] | None = None,
        segment_type: str = _SEGMENT_TOOL_CALL,
        iteration: int | None = None,
        group_id: str | None = None,
    ):
        """Record or refresh tool_call segment."""
        if not self._should_capture("tool"):
            logger.info(
                "[StreamingHandler] _record_tool_call_segment skipped: tool_name=%s, iteration=%s, group_id=%s",
                tool_name,
                iteration,
                group_id,
            )
            return

        shell_segment_key = _shell_background_command_segment_key(tool_name, tool_args)
        segment = self._find_or_create_tool_call_segment(
            tool_call_id=tool_call_id,
            segment_type=segment_type,
            iteration=None if shell_segment_key else iteration,
            group_id=group_id,
            tool_name=tool_name,
            segment_key=shell_segment_key,
        )

        if segment_type:
            segment["type"] = segment_type
        if shell_segment_key and tool_call_id:
            segment["tool_call_id"] = tool_call_id
        if tool_name is not None:
            segment["tool_name"] = tool_name
        if tool_args is not None:
            segment["tool_args"] = tool_args
        if provider is not None:
            segment["provider"] = provider
        segment["step"] = step
        segment["processor_name"] = processor_name
        if metadata:
            segment["metadata"] = metadata
        if group_id:
            segment["group_id"] = group_id
        segment.pop("live_progress_only", None)
        segment.pop("partial_arguments", None)
        if segment.get("completed") is False:
            segment.pop("completed", None)
        if str(segment.get("status") or "").strip().lower() in {
            "generating",
            "started",
            "partial",
            "streaming",
            "arguments_delta",
        }:
            segment.pop("status", None)

    def _record_tool_progress_segment(
        self,
        *,
        tool_call_id: str | None,
        tool_name: str | None,
        partial_arguments: Any = None,
        provider: str | None,
        step: int,
        processor_name: str | None,
        group_id: str | None = None,
    ):
        """Record live-only provider tool-call progress without committing execution semantics."""
        if not self._should_capture("tool"):
            logger.info(
                "[StreamingHandler] _record_tool_progress_segment skipped: tool_name=%s, group_id=%s",
                tool_name,
                group_id,
            )
            return

        segment = self._find_or_create_tool_call_segment(
            tool_call_id=tool_call_id,
            segment_type=_SEGMENT_TOOL_CALL,
            iteration=None,
            group_id=group_id,
            tool_name=tool_name,
        )
        segment["type"] = _SEGMENT_TOOL_CALL
        if tool_call_id:
            segment["tool_call_id"] = tool_call_id
        if tool_name is not None:
            segment["tool_name"] = tool_name
        if partial_arguments is not None:
            segment["partial_arguments"] = partial_arguments
            segment["tool_args"] = partial_arguments
        if provider is not None:
            segment["provider"] = provider
        segment["step"] = step
        segment["processor_name"] = processor_name
        if group_id:
            segment["group_id"] = group_id
        segment["live_progress_only"] = True
        segment["status"] = "generating"
        segment["completed"] = False
        segment["isExecuting"] = True

    def _find_or_create_tool_call_segment(
        self,
        *,
        tool_call_id: str | None,
        segment_type: str,
        iteration: int | None,
        group_id: str | None,
        tool_name: str | None,
        segment_key: str | None = None,
    ) -> dict[str, Any]:
        existing_segment = self._get_indexed_tool_segment(tool_call_id=tool_call_id, iteration=iteration, segment_key=segment_key)

        if existing_segment and existing_segment.get("result") and segment_key is None:
            logger.debug(
                "🔄 [SegmentRecorder] tool_call_id=%s (iter=%s) already has result, creating NEW segment",
                tool_call_id,
                iteration,
            )
            return self._create_new_tool_segment(
                tool_call_id=tool_call_id,
                segment_type=segment_type,
                iteration=iteration,
                group_id=group_id,
                replace_completed=True,
                tool_name=tool_name,
            )

        if existing_segment:
            logger.debug(
                "⚠️ [SegmentRecorder] REUSING existing segment: tool_call_id=%s, iteration=%s, tool_name=%s, segment_id=%s",
                tool_call_id,
                iteration,
                tool_name,
                id(existing_segment),
            )
            return existing_segment

        return self._create_new_tool_segment(
            tool_call_id=tool_call_id,
            segment_type=segment_type,
            iteration=iteration,
            group_id=group_id,
            replace_completed=False,
            tool_name=tool_name,
            segment_key=segment_key,
        )

    def _get_indexed_tool_segment(
        self,
        *,
        tool_call_id: str | None,
        iteration: int | None,
        segment_key: str | None = None,
    ) -> dict[str, Any] | None:
        if segment_key:
            return self._tool_segment_index.get(segment_key)
        if not tool_call_id:
            return None

        if iteration is not None:
            unique_key = f"{tool_call_id}__iter{iteration}"
            indexed_segment = self._tool_segment_index.get(unique_key)
            if indexed_segment:
                return indexed_segment
            # Provider-streamed tool_call segments may be created before the
            # recursion executor attaches its iteration-scoped result event.
            # Fall back to the canonical provider call id so Anthropic
            # tool_use_id-started segments are updated instead of creating a
            # duplicate fallback result segment.
            return self._tool_segment_index.get(tool_call_id)

        return self._tool_segment_index.get(tool_call_id)

    def _create_new_tool_segment(
        self,
        *,
        tool_call_id: str | None,
        segment_type: str,
        iteration: int | None,
        group_id: str | None,
        replace_completed: bool,
        tool_name: str | None,
        segment_key: str | None = None,
    ) -> dict[str, Any]:
        segment = {
            "type": segment_type,
            "tool_call_id": tool_call_id,
            "iteration": iteration,
            "group_id": group_id,
            "timestamp": utc_now_iso(),
            "isExecuting": True,
        }
        self._append_cognitive_segment(segment)
        self._register_tool_segment(tool_call_id, segment, iteration, segment_key=segment_key)

        marker = "(replacing completed)" if replace_completed else ""
        logger.debug(
            "🆕 [SegmentRecorder] CREATED new segment %s: tool_call_id=%s, iteration=%s, tool_name=%s, segment_id=%s, total_segments=%d",
            marker,
            tool_call_id,
            iteration,
            tool_name,
            id(segment),
            len(self.cognitive_segments),
        )
        return segment

    def _update_tool_segment(
        self,
        *,
        tool_call_id: str | None,
        result: Any = None,
        error: str | None = None,
        raw_event: dict[str, Any] | None = None,
        iteration: int | None = None,
        group_id: str | None = None,
    ):
        """Update final result/error fields on tool-call segment."""
        if not self._should_capture("tool"):
            return

        result_segment_key = _shell_background_command_segment_key(
            raw_event.get("tool_name") if isinstance(raw_event, dict) else None,
            raw_event.get("tool_args") if isinstance(raw_event, dict) else None,
            result,
        )
        segment = self._locate_or_create_tool_result_segment(
            tool_call_id=tool_call_id,
            iteration=None if result_segment_key else iteration,
            raw_event=raw_event,
            group_id=group_id,
            segment_key=result_segment_key,
        )

        normalized_result = self._write_tool_result(segment=segment, result=result)
        self._apply_tool_completion_status(segment=segment, error=error, normalized_result=normalized_result)
        self._apply_tool_event_payload(segment=segment, raw_event=raw_event)

    def _update_native_tool_segment_from_update(
        self,
        *,
        tool_call_id: str,
        data: dict[str, Any],
        raw_event: dict[str, Any] | None,
    ) -> None:
        """Apply live native-tool progress without closing the open native tool segment."""
        if not self._should_capture("tool"):
            return

        segment = self._get_indexed_tool_segment(
            tool_call_id=tool_call_id,
            iteration=None,
        )
        if segment is None:
            segment = self._locate_or_create_tool_result_segment(
                tool_call_id=tool_call_id,
                iteration=None,
                raw_event=raw_event,
                group_id=None,
            )

        if data:
            segment["progress"] = data
        status = ""
        if isinstance(data, dict):
            status = str(data.get("status") or "").strip()
        if status:
            segment["status"] = status
        segment["completed"] = False
        segment["isExecuting"] = True
        self._apply_tool_event_payload(segment=segment, raw_event=raw_event)

    def _close_open_native_tool_segments_for_stream_error(
        self,
        *,
        stream_error: dict[str, Any],
    ) -> list[str]:
        if not self._should_capture("tool"):
            return []

        raw_error = stream_error.get("error")
        error_message = str(raw_error).strip() if raw_error not in (None, "") else "Provider stream interrupted before native tool completed"
        closed_tool_call_ids: list[str] = []

        for segment in self.cognitive_segments:
            if not isinstance(segment, dict):
                continue
            if normalize_segment_type(segment.get("type")) != _SEGMENT_NATIVE_TOOL_CALL:
                continue
            if segment.get("completed") is True:
                continue

            tool_call_id = str(segment.get("tool_call_id") or "").strip()
            result_payload: dict[str, Any] = {
                "status": "failed",
                "error": error_message,
                "stream_error": copy.deepcopy(stream_error),
            }
            if tool_call_id:
                result_payload["tool_call_id"] = tool_call_id
            tool_name = segment.get("tool_name")
            if isinstance(tool_name, str) and tool_name.strip():
                result_payload["tool_name"] = tool_name.strip()
            provider = segment.get("provider")
            if isinstance(provider, str) and provider.strip():
                result_payload["provider"] = provider.strip()

            segment["result"] = result_payload
            segment["completed"] = True
            segment["isExecuting"] = False
            segment["isSuccess"] = False
            segment["error"] = error_message
            segment["status"] = "failed"
            if tool_call_id:
                closed_tool_call_ids.append(tool_call_id)

        return closed_tool_call_ids

    def _locate_or_create_tool_result_segment(
        self,
        *,
        tool_call_id: str | None,
        iteration: int | None,
        raw_event: dict[str, Any] | None,
        group_id: str | None,
        segment_key: str | None = None,
    ) -> dict[str, Any]:
        segment = self._get_indexed_tool_segment(tool_call_id=tool_call_id, iteration=iteration, segment_key=segment_key)
        if segment:
            if segment_key and tool_call_id:
                segment["tool_call_id"] = tool_call_id
            logger.debug(
                "📍 [SegmentRecorder] Found existing segment for tool_call_id=%s, current_result=%s",
                tool_call_id,
                str(segment.get("result", "NOT_SET"))[:50] if segment.get("result") else "None",
            )
            return segment

        is_native = bool(raw_event and raw_event.get("provider"))
        segment_type = _SEGMENT_NATIVE_TOOL_CALL if is_native else _SEGMENT_TOOL_CALL
        logger.warning(
            "[StreamingHandler] Creating fallback segment for tool_call_id=%s, type=%s",
            tool_call_id,
            segment_type,
        )

        segment = {
            "type": segment_type,
            "tool_call_id": tool_call_id,
            "timestamp": utc_now_iso(),
        }
        if group_id:
            segment["group_id"] = group_id
        if is_native and raw_event:
            segment["provider"] = raw_event.get("provider")

        self._append_cognitive_segment(segment)
        self._register_tool_segment(tool_call_id, segment, iteration, segment_key=segment_key)
        return segment

    def _write_tool_result(self, *, segment: dict[str, Any], result: Any) -> Any:
        if self._should_capture("tool_output"):
            normalized_result = result if result is not None else ""
            segment["result"] = normalized_result
            logger.debug(
                "✅ [SegmentRecorder] Updated segment result: tool_call_id=%s, new_result=%s, segment_id=%s",
                segment.get("tool_call_id"),
                str(normalized_result)[:100],
                id(segment),
            )
            return normalized_result

        logger.debug(
            "🙈 [SegmentRecorder] Skipped capturing result for tool_call_id=%s (tool_output=False)",
            segment.get("tool_call_id"),
        )
        if "result" not in segment:
            segment["result"] = None
        return None

    def _apply_tool_completion_status(
        self,
        *,
        segment: dict[str, Any],
        error: str | None,
        normalized_result: Any,
    ) -> None:
        segment["completed"] = True
        segment["isExecuting"] = False

        if error:
            segment["error"] = error
            segment["isSuccess"] = False
            if not normalized_result:
                segment["result"] = f"Error: {error}"
            return

        segment.pop("error", None)
        segment["isSuccess"] = True

    def _apply_tool_event_payload(self, *, segment: dict[str, Any], raw_event: dict[str, Any] | None) -> None:
        if raw_event is None:
            return

        if not segment.get("tool_name"):
            segment["tool_name"] = raw_event.get("tool_name")
        if not segment.get("tool_args"):
            segment["tool_args"] = raw_event.get("tool_args")

        self._apply_tool_metadata_fields(segment=segment, raw_event=raw_event)

    def _apply_tool_metadata_fields(self, *, segment: dict[str, Any], raw_event: dict[str, Any]) -> None:
        debug_enabled = logger.isEnabledFor(logging.DEBUG)
        if debug_enabled:
            artifact_data = raw_event.get("artifact_data")
            logger.debug(
                "[_update_tool_segment] UTCP metadata check: tool_call_id=%s, segment_id=%s, raw_event keys=%s, "
                "output_type=%s, hide_tool_call=%s, saved_images_count=%s, saved_videos_count=%s, "
                "has_artifact_data=%s, artifact_data_keys=%s",
                segment.get("tool_call_id"),
                id(segment),
                list(raw_event.keys()),
                raw_event.get("output_type"),
                raw_event.get("hide_tool_call"),
                len(raw_event.get("saved_images", [])),
                len(raw_event.get("saved_videos", [])),
                artifact_data is not None,
                list(artifact_data.keys()) if artifact_data else [],
            )

        output_type = raw_event.get("output_type")
        if output_type and output_type != "default":
            segment["output_type"] = output_type
            if debug_enabled:
                logger.debug("[_update_tool_segment] Saved output_type=%s to segment", output_type)

        hide_tool_call = raw_event.get("hide_tool_call")
        if hide_tool_call is not None:
            segment["hide_tool_call"] = hide_tool_call
            if debug_enabled:
                logger.debug("[_update_tool_segment] Saved hide_tool_call=%s to segment", hide_tool_call)

        saved_images = raw_event.get("saved_images")
        if saved_images:
            segment["saved_images"] = saved_images
            if debug_enabled:
                logger.debug("[_update_tool_segment] Saved saved_images (count=%d) to segment", len(saved_images))

        saved_videos = raw_event.get("saved_videos")
        if saved_videos:
            segment["saved_videos"] = saved_videos
            if debug_enabled:
                logger.debug("[_update_tool_segment] Saved saved_videos (count=%d) to segment", len(saved_videos))

        artifact_data = raw_event.get("artifact_data")
        if artifact_data:
            segment["artifact_data"] = artifact_data
            if debug_enabled:
                logger.debug(
                    "[_update_tool_segment] Saved artifact_data to segment: viewport_id=%s",
                    artifact_data.get("viewport_id"),
                )

        for marker_field in _TOOL_RESULT_PROJECTION_MARKER_FIELDS:
            if marker_field in raw_event:
                segment[marker_field] = copy.deepcopy(raw_event.get(marker_field))

        if debug_enabled:
            logger.debug(
                "[_update_tool_segment] AFTER update: segment keys=%s, has_output_type=%s, has_saved_images=%s, "
                "has_saved_videos=%s, has_artifact_data=%s",
                list(segment.keys()),
                "output_type" in segment,
                "saved_images" in segment,
                "saved_videos" in segment,
                "artifact_data" in segment,
            )
