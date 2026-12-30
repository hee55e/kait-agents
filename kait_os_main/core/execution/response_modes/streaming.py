"""
Streaming Response Handler - 스트리밍 응답 처리

모듈은 퍼사드(StreamingHandler)만 제공하고,
실제 책임은 mixin 모듈로 분리한다.
"""

from __future__ import annotations

from kait_os_main.utils.sse_helper import SSEHelper

from .streaming_parts.core.constants import _SEGMENT_CONTENT
from .streaming_parts.runtime.context import StreamingContextMixin
from .streaming_parts.execution.core_chunk_handlers import StreamingCoreChunkHandlersMixin
from .streaming_parts.execution.loop import StreamingLoopMixin
from .streaming_parts.execution.media_chunk_handlers import StreamingMediaChunkHandlersMixin
from .streaming_parts.execution.persistence import StreamingPersistenceMixin
from .streaming_parts.execution.tool_segment import StreamingToolSegmentMixin


class StreamingHandler(
    StreamingContextMixin,
    StreamingToolSegmentMixin,
    StreamingCoreChunkHandlersMixin,
    StreamingMediaChunkHandlersMixin,
    StreamingLoopMixin,
    StreamingPersistenceMixin,
):
    """스트리밍 응답 처리 퍼사드."""

    def __init__(self):
        self.sse = SSEHelper()
        self.cognitive_segments = []
        self.response_metadata = {}
        self.segment_context = {"group_id": None, "node_id": None}
        self.capture_config = {
            _SEGMENT_CONTENT: True,
            "tool": True,
            "tool_output": True,
            "api_response": False,
        }
        self._tool_segment_index = {}
        self._active_provider: str | None = None
        self._active_model_name: str | None = None
        self._active_overflow_recovery_mode: str | None = None
