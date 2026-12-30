from __future__ import annotations

import copy
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_LOG_KEY,
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.error_payload import normalize_raw_error_snapshot
from kait_os_main.core.common.persistable_processors import set_persistable_processors
from kait_os_main.schemas.conversation import ConversationTurnRequest

logger = logging.getLogger(__name__)

_STREAM_HANDLER_CONTROL_KEY = "_stream_handler_control"
_STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH = "drop_passthrough"


class ConversationOrchestrationTerminalMixin:
    async def _emit_stream_exception_events(
        self,
        *,
        error: Exception,
        request: ConversationTurnRequest,
        ai_instance,
        session_id: UUID,
        background_tasks,
        request_info,
        interrupt_mode: str,
        latest_cognitive_segments: list[dict[str, Any]] | None,
        start_time: float,
        attachment_handler,
    ):
        logger.error(
            "[ConversationService] Orchestrator stream failed; normalizing as synthetic pipeline_interrupted: %s",
            error,
            exc_info=True,
        )
        async for routed_event in self._emit_synthetic_pipeline_interrupted_from_exception(
            error=error,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            background_tasks=background_tasks,
            request_info=request_info,
            interrupt_mode=interrupt_mode,
            latest_cognitive_segments=latest_cognitive_segments,
            start_time=start_time,
            attachment_handler=attachment_handler,
        ):
            yield routed_event

    def _resolve_stream_exception_reason(self, error: Exception) -> str:
        resolver = getattr(self, "_derive_stream_error_reason", None)
        reason: str | None = None
        if callable(resolver):
            try:
                derived = resolver(error)
                reason = str(derived).strip().lower() if derived is not None else None
            except Exception as derive_exc:
                logger.debug("[ConversationService] Failed to derive stream error reason: %s", derive_exc)

        if not reason:
            error_type = type(error).__name__.lower()
            reason = "timeout" if "timeout" in error_type else "error"

        if reason == "error" or reason.startswith("error_"):
            return reason
        return f"error_{reason}"

    def _build_synthetic_pipeline_interrupted_event_data(
        self,
        *,
        error: Exception,
        reason: str,
        latest_cognitive_segments: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        final_response = self.stream_handler.full_ai_response
        if final_response in (None, "", []):
            final_response = self.stream_handler.ui_response_stream or ""

        metadata: dict[str, Any] = {}
        existing_metadata = getattr(self.stream_handler, "metadata", None)
        if isinstance(existing_metadata, dict):
            metadata.update(copy.deepcopy(existing_metadata))

        segments_snapshot = latest_cognitive_segments or self.stream_handler.last_cognitive_segments
        current_segments = materialize_cognitive_segments_from_metadata(metadata)
        if isinstance(segments_snapshot, list) and segments_snapshot and not current_segments:
            metadata = with_materialized_cognitive_segments(
                metadata,
                fallback_segments=copy.deepcopy(segments_snapshot),
            )
        segments_log = getattr(self.stream_handler, "cognitive_segments_log", None)
        if isinstance(segments_log, list) and segments_log:
            metadata = with_materialized_cognitive_segments(
                metadata,
                log_entries=copy.deepcopy(segments_log),
                fallback_segments=materialize_cognitive_segments_from_metadata(metadata),
            )
        # Synthetic interruptions follow the normal terminal projection rule:
        # keep the materialized latest snapshot, not the cumulative raw log.
        metadata.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)
        metadata.setdefault("synthetic_interrupted", True)
        metadata.setdefault("synthetic_interrupted_source", "orchestrator_stream_exception")
        error_message = str(error)
        provider_raw_error = normalize_raw_error_snapshot(error)

        payload = {
            "event": "pipeline_interrupted",
            "data": {
                "final_response": final_response,
                "interrupted": True,
                "reason": reason,
                "message": error_message,
                "error_message": error_message,
                "error_info": {
                    "message": error_message,
                    "raw_error": error_message,
                    "type": type(error).__name__,
                    "provider_raw_error": provider_raw_error,
                },
                "pipeline_state": {},
                "metadata": metadata,
            },
        }
        set_persistable_processors(payload["data"], [])
        return payload

    async def _emit_synthetic_pipeline_interrupted_from_exception(
        self,
        *,
        error: Exception,
        request: ConversationTurnRequest,
        ai_instance,
        session_id: UUID,
        background_tasks,
        request_info,
        interrupt_mode: str,
        latest_cognitive_segments: list[dict[str, Any]] | None,
        start_time: float,
        attachment_handler,
    ):
        reason = self._resolve_stream_exception_reason(error)
        synthetic_event_data = self._build_synthetic_pipeline_interrupted_event_data(
            error=error,
            reason=reason,
            latest_cognitive_segments=latest_cognitive_segments,
        )
        processed = await self.stream_handler.process_event(synthetic_event_data, attachment_handler)
        if (
            isinstance(processed, dict)
            and processed.get(_STREAM_HANDLER_CONTROL_KEY) == _STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH
        ):
            logger.warning(
                "[ConversationService] Synthetic terminal event dropped by stream handler control=%s",
                _STREAM_HANDLER_CONTROL_DROP_PASSTHROUGH,
            )
            return
        if not isinstance(processed, dict):
            raise RuntimeError("Failed to normalize synthetic pipeline_interrupted event")

        async for routed_event in self._handle_terminal_stream_event(
            event_data=synthetic_event_data,
            processed=processed,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            background_tasks=background_tasks,
            request_info=request_info,
            interrupt_mode=interrupt_mode,
            latest_cognitive_segments=latest_cognitive_segments,
            start_time=start_time,
        ):
            yield routed_event

    def _capture_cognitive_segments_update(self, processed: dict[str, Any]) -> list[dict[str, Any]] | None:
        """Return the backend-owned cognitive snapshot.

        ``processed['segments']`` may be a live-emittable projection with
        token-owned content stripped.  The StreamHandler remains the persistence /
        recovery owner for the full snapshot, exposed as ``internal_segments``.
        Never let the live projection overwrite ``last_cognitive_segments``.
        """
        internal_segments = processed.get("internal_segments")
        if isinstance(internal_segments, list):
            self.stream_handler.last_cognitive_segments = internal_segments
            return internal_segments
        segments = processed.get("segments")
        if not isinstance(segments, list):
            return None
        self.stream_handler.last_cognitive_segments = segments
        return segments
