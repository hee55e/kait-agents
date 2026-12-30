from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kait_os_main.core.common.segment import OutputSegment

logger = logging.getLogger(__name__)


class ExecutionContextObservabilityMixin:
    """Tracing/logging/segment accumulation behavior for ExecutionContext."""

    def __post_init__(self):
        """초기화 후 처리"""
        if not hasattr(self, "_lock") or self._lock is None:
            self._lock = asyncio.Lock()

    def next_sequence(self) -> int:
        """다음 시퀀스 번호 반환 (Lock 없이 사용 가능 - 정수 증가)"""
        self._event_sequence += 1
        return self._event_sequence

    async def add_trace(self, event: str, node_id: str | None = None, details: dict | None = None) -> None:
        """실행 추적 로그 추가 (원자성 보장)"""
        async with self._lock:
            trace_entry = {
                "timestamp": datetime.now().isoformat(),
                "sequence": self.next_sequence(),
                "event": event,
                "node_id": node_id or self.current_node_id,
                "details": details or {},
            }
            self.traces.append(trace_entry)
            if len(self.traces) > 2000:
                self.traces = self.traces[-1500:]

    async def add_log(self, log_entry: dict) -> None:
        """로그 항목 추가 (자동 트리밍 포함)"""
        async with self._lock:
            self.accumulated_logs.append(log_entry)
            if len(self.accumulated_logs) > 1000:
                logger.warning(
                    f"[ExecutionContext] 로그 1000개 초과 ({len(self.accumulated_logs)}개) - 오래된 로그 200개 제거"
                )
                self.accumulated_logs = self.accumulated_logs[-800:]

    async def add_executed_processor(self, processor_info: dict) -> None:
        """실행된 프로세서 정보 기록 (자동 트리밍)."""
        async with self._lock:
            self.executed_processors.append(processor_info)
            if len(self.executed_processors) > 500:
                logger.warning(
                    f"[ExecutionContext] 프로세서 500개 초과 ({len(self.executed_processors)}개) - "
                    f"오래된 프로세서 기록 100개 제거"
                )
                self.executed_processors = self.executed_processors[-400:]

    async def add_output_segment(self, segment: "OutputSegment") -> None:
        """OutputSegment 추가 및 persist=True인 경우 레거시 로그 동기화."""
        from kait_os_main.core.common.segment import should_persist

        async with self._lock:
            self.output_segments.append(segment)
            if len(self.output_segments) > 500:
                logger.warning(
                    f"[ExecutionContext] segment 500개 초과 ({len(self.output_segments)}개) - 오래된 segment 100개 제거"
                )
                self.output_segments = self.output_segments[-400:]

            if should_persist(segment):
                processor_info = {
                    "processor_name": segment.get("processor_name"),
                    "processor_id": segment.get("node_id"),
                    "step": segment.get("step"),
                    "output": segment.get("content"),
                    "metadata": {
                        "segment_type": segment.get("type"),
                        "style": segment.get("style"),
                    },
                    "config": {},
                }
                self.executed_processors.append(processor_info)

    def record_timestamp(self, role: str, message_id: str | None = None) -> None:
        """대화 타임스탬프 기록 (자동 트리밍 포함)"""
        self.conversation_timestamps.append(
            {
                "timestamp": datetime.now(),
                "role": role,
                "message_id": message_id,
                "session_id": self.session_id,
                "step": self.current_step,
            }
        )
        logger.debug(f"[ExecutionContext] Recorded timestamp for {role} at step {self.current_step}")
        if len(self.conversation_timestamps) > 200:
            self.conversation_timestamps = self.conversation_timestamps[-150:]
