"""Shared event serialization helpers for pipeline orchestrator."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.events import normalize_event_envelope
from kait_os_main.utils.json_utils import safe_json_dumps

from ...graph.events import EventAdapter, ExecutionEvent

logger = logging.getLogger("kait_os_main.core.orchestration.pipeline_orchestrator")


class PipelineOrchestratorEventMixin:
    def _serialize_graph_event(
        self,
        event: Any,
        *,
        yield_original_event: bool = False,
    ) -> tuple[list[str | ExecutionEvent], bool]:
        """GraphExecutor 이벤트를 외부 스트림 포맷으로 변환."""
        outputs: list[str | ExecutionEvent] = []
        was_interrupted = False

        if self._looks_like_execution_event(event):
            if yield_original_event:
                outputs.append(event)
            elif not self._is_internal_execution_event(event):
                outputs.append(event.to_sse())

            if self._normalize_event_type_value(event.event_type) == "pipeline_interrupted":
                was_interrupted = True
            return outputs, was_interrupted

        if isinstance(event, dict):
            if not event.get("_internal"):
                normalized = normalize_event_envelope(event) or event
                outputs.append(safe_json_dumps(normalized, ensure_ascii=False))
            return outputs, was_interrupted

        if isinstance(event, str):
            outputs.append(event)

        return outputs, was_interrupted

    @staticmethod
    def _looks_like_execution_event(event: Any) -> bool:
        return hasattr(event, "event_type") and hasattr(event, "data")

    def _is_internal_execution_event(self, event: Any) -> bool:
        try:
            if EventAdapter.is_internal_event(event):
                return True
        except Exception as exc:
            logger.debug("[EventMixin] EventAdapter.is_internal_event check failed: %s", exc)

        if self._normalize_event_type_value(getattr(event, "event_type", None)) == "internal":
            return True

        data = getattr(event, "data", None)
        if isinstance(data, dict):
            return bool(data.get("_internal"))
        return False

    @staticmethod
    def _normalize_event_type_value(event_type: Any) -> str:
        if hasattr(event_type, "value"):
            candidate = event_type.value
            return candidate if isinstance(candidate, str) else safe_json_dumps(candidate, ensure_ascii=False)
        if isinstance(event_type, str):
            return event_type
        return safe_json_dumps(event_type, ensure_ascii=False)
