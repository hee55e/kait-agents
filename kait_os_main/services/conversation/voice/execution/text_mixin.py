"""Mixin providing text event parsing and queue emission helpers."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .text_streaming import (
    emit_ready_chunks,
    extract_preemptive_chunk,
    extract_text_fragment,
    extract_text_from_event_data,
    extract_text_from_pipeline_data,
    force_flush_text_buffer,
    parse_stream_event,
    should_force_flush,
    split_sentences,
)

logger = logging.getLogger(__name__)


class VoiceTextStreamingMixin:
    """Compatibility adapters around text streaming helper functions."""

    def _parse_stream_event(self, raw_event: Any) -> dict[str, Any] | None:
        return parse_stream_event(raw_event)

    def _split_sentences(self, buffer: str) -> tuple[list[str], str]:
        return split_sentences(buffer)

    async def _emit_ready_chunks(
        self,
        *,
        text_buffer: str,
        sentence_queue: Any,
        resolved_engine: str,
        last_emit_at: float,
    ) -> tuple[str, bool]:
        return await emit_ready_chunks(
            text_buffer=text_buffer,
            sentence_queue=sentence_queue,
            resolved_engine=resolved_engine,
            last_emit_at=last_emit_at,
        )

    def _extract_text_fragment(
        self,
        parsed_event: dict[str, Any],
        *,
        has_stream_tokens: bool,
        has_any_text_fragment: bool = False,
    ) -> str:
        return extract_text_fragment(
            parsed_event,
            has_stream_tokens=has_stream_tokens,
            has_any_text_fragment=has_any_text_fragment,
        )

    @staticmethod
    def _extract_text_from_event_data(data: dict[str, Any]) -> str:
        return extract_text_from_event_data(data)

    @staticmethod
    def _extract_text_from_pipeline_data(data: dict[str, Any]) -> str:
        return extract_text_from_pipeline_data(data)

    @staticmethod
    def _should_force_flush(event_type: str) -> bool:
        return should_force_flush(event_type)

    @staticmethod
    def _force_flush_text_buffer(buffer: str) -> tuple[str | None, str]:
        return force_flush_text_buffer(buffer)

    def _extract_preemptive_chunk(self, buffer: str, *, allow_short: bool = False) -> tuple[str | None, str]:
        return extract_preemptive_chunk(buffer, allow_short=allow_short)

    @staticmethod
    async def _emit_stream_event(
        callback: Callable[[dict[str, Any]], Awaitable[None]],
        parsed: dict[str, Any],
    ) -> None:
        try:
            await callback(parsed)
        except Exception as callback_exc:
            logger.debug("[VoiceService] stream event callback failed: %s", callback_exc)


__all__ = ["VoiceTextStreamingMixin"]
