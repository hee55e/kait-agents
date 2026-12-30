"""Media/usage/error chunk handlers for StreamingHandler."""

from __future__ import annotations

import copy
import logging
from typing import Any

from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.core.common.token_usage import (
    build_token_grid_payload,
    build_token_usage_payload,
    merge_usage_snapshots,
    normalize_usage_payload,
)

from ..core.constants import (
    _CHUNK_IMAGE,
    _SEGMENT_AUDIO_GENERATION,
    _SEGMENT_CONTENT,
    _SEGMENT_IMAGE_GENERATION,
    _SEGMENT_VIDEO_GENERATION,
    _SEGMENT_VISUAL_BLOCK,
    _SSE_LLM_TOKEN,
    _SSE_TOKEN_GRID_UPDATE,
    _SSE_VISUAL_BLOCK,
)

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")


class StreamingMediaChunkHandlersMixin:
    def _append_media_segment(
        self,
        *,
        segment_type: str,
        step: int,
        processor_name: str | None,
        field_name: str,
        field_value: Any,
    ) -> None:
        if not self._should_capture(_SEGMENT_CONTENT):
            return

        from ..core.media_helpers import build_media_segment

        self._append_cognitive_segment(
            build_media_segment(
                segment_type=segment_type,
                step=step,
                processor_name=processor_name,
                field_name=field_name,
                field_value=field_value,
            )
        )

    def _handle_image_delta_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        current_content_segment: dict[str, Any] | None,
        gathered: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """image/image_url 청크를 처리하고 SSE 이벤트 + content 세그먼트 상태를 반환."""
        from ..core.media_helpers import build_llm_token_payload

        self._close_active_content_segment(current_content_segment)
        gathered["content"].append(chunk)
        logger.info("[StreamingHandler] Streaming image chunk: %s", chunk.get("type"))

        token_payload = build_llm_token_payload(
            step=step,
            processor_name=processor_name,
            delta=chunk,
        )
        event = self.sse.create_event(
            _SSE_LLM_TOKEN,
            self._attach_parallel_context(token_payload),
        )
        return event, None

    def _handle_grounding_metadata_chunk(self, *, chunk: dict[str, Any], gathered: dict[str, Any]) -> dict[str, Any] | str | None:
        """grounding metadata를 수집하고 citation용 SSE 이벤트도 보존한다."""
        from ..core.media_helpers import extract_chunk_data

        metadata_payload = extract_chunk_data(chunk)
        if metadata_payload:
            gathered["metadata"]["grounding_metadata"] = metadata_payload
            return self.sse.create_event("grounding_metadata", self._attach_parallel_context(metadata_payload))
        return None

    def _handle_image_generation_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[list[dict[str, Any] | str], dict[str, Any] | None]:
        """image_generation 청크 처리."""
        from ..core.media_helpers import (
            build_image_generation_event_payload,
            build_llm_token_payload,
        )

        image = chunk.get("image")
        image_data = image if isinstance(image, dict) else {}
        logger.info("[StreamingHandler] Recording image generation: %s", image_data.get("filename"))

        self._close_active_content_segment(current_content_segment)
        self._append_media_segment(
            segment_type=_SEGMENT_IMAGE_GENERATION,
            step=step,
            processor_name=processor_name,
            field_name="image",
            field_value=image_data,
        )

        token_payload = build_llm_token_payload(
            step=step,
            processor_name=processor_name,
            delta={"type": _CHUNK_IMAGE, "image": image_data},
        )
        image_event_payload = build_image_generation_event_payload(
            step=step,
            processor_name=processor_name,
            image_data=image_data,
        )

        events = [
            self.sse.create_event(_SSE_LLM_TOKEN, self._attach_parallel_context(token_payload)),
            self.sse.create_event("image_generation", self._attach_parallel_context(image_event_payload)),
        ]
        return events, None

    def _handle_audio_generation_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """audio_generation 청크 처리."""
        from ..core.media_helpers import build_llm_token_payload

        audio = chunk.get("audio")
        audio_data = audio if isinstance(audio, dict) else {}
        logger.info("[StreamingHandler] Recording audio generation: %s", audio_data.get("filename"))

        self._append_media_segment(
            segment_type=_SEGMENT_AUDIO_GENERATION,
            step=step,
            processor_name=processor_name,
            field_name="audio",
            field_value=audio_data,
        )

        token_payload = build_llm_token_payload(
            step=step,
            processor_name=processor_name,
            delta={"type": "audio", "audio": audio_data},
        )
        return self.sse.create_event(_SSE_LLM_TOKEN, self._attach_parallel_context(token_payload))

    def _handle_video_generation_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """video_generation 청크 처리."""
        from ..core.media_helpers import build_llm_token_payload

        video = chunk.get("video")
        video_data = video if isinstance(video, dict) else {}
        logger.info("[StreamingHandler] Recording video generation: %s", video_data.get("filename"))

        self._append_media_segment(
            segment_type=_SEGMENT_VIDEO_GENERATION,
            step=step,
            processor_name=processor_name,
            field_name="video",
            field_value=video_data,
        )

        token_payload = build_llm_token_payload(
            step=step,
            processor_name=processor_name,
            delta={"type": "video", "video": video_data},
        )
        return self.sse.create_event(_SSE_LLM_TOKEN, self._attach_parallel_context(token_payload))

    def _handle_visual_block_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """visual_block 청크 처리."""
        from ..core.media_helpers import (
            build_visual_block_event_payload,
            extract_chunk_data,
        )

        visual_block = chunk.get("visual_block")
        visual_data = visual_block if isinstance(visual_block, dict) else extract_chunk_data(chunk)
        logger.info(
            "[StreamingHandler] Recording visual block: type=%s, title=%s",
            visual_data.get("block_type"),
            visual_data.get("title"),
        )

        self._append_media_segment(
            segment_type=_SEGMENT_VISUAL_BLOCK,
            step=step,
            processor_name=processor_name,
            field_name="visual_block",
            field_value=visual_data,
        )

        visual_payload = build_visual_block_event_payload(
            step=step,
            processor_name=processor_name,
            visual_data=visual_data,
        )
        return self.sse.create_event(_SSE_VISUAL_BLOCK, self._attach_parallel_context(visual_payload))

    def _handle_usage_metadata_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        recursion_iteration: int | None = None,
    ) -> list[dict[str, Any] | str]:
        """usage_metadata 청크 처리."""
        from ..core.media_helpers import build_usage_event_payload

        usage = chunk.get("usage")
        usage_data = usage if isinstance(usage, dict) else {}
        normalized_usage = normalize_usage_payload(usage_data)
        merged_usage = merge_usage_snapshots(self.response_metadata.get("usage"), normalized_usage)
        if merged_usage:
            self.response_metadata["usage"] = merged_usage

        usage_payload = build_usage_event_payload(
            step=step,
            processor_name=processor_name,
            usage_data=merged_usage or normalized_usage,
        )
        tool_context_trace = self.response_metadata.get("tool_context_trace")
        token_usage = build_token_usage_payload(
            usage=merged_usage or normalized_usage,
            iteration=recursion_iteration,
            prompt_snapshot=getattr(self, "_active_prompt_snapshot", None),
            context_token_trace=getattr(self, "_active_context_token_trace", None),
            tool_binding_trace=getattr(self, "_active_tool_binding_trace", None),
            tool_context_trace=tool_context_trace if isinstance(tool_context_trace, dict) else None,
            overflow_recovery_mode=self._active_overflow_recovery_mode,
        )
        billing_payload = build_token_billing_payload(
            usage=merged_usage or normalized_usage,
            token_usage=token_usage,
            provider=self._active_provider,
            model_name=self._active_model_name,
            scope="response",
        )
        if isinstance(billing_payload, dict):
            self.response_metadata["billing"] = billing_payload

        events: list[dict[str, Any] | str] = []
        if token_usage:
            usage_payload["token_usage"] = token_usage
            if isinstance(billing_payload, dict):
                usage_payload["billing"] = billing_payload
            grid_payload = build_token_grid_payload(
                token_usage,
                step=step,
                processor_name=processor_name,
            )
            if grid_payload:
                events.append(
                    self.sse.create_event(
                        _SSE_TOKEN_GRID_UPDATE,
                        self._attach_parallel_context(grid_payload),
                    )
                )

        events.insert(0, self.sse.create_event("token_usage", self._attach_parallel_context(usage_payload)))
        return events

    @staticmethod
    def _raise_retryable_provider_exhaustion(chunk: dict[str, Any]) -> None:
        from kait_os_main.core.execution.response_modes.exceptions import (
            ProviderRetryExhaustedBeforePayloadError,
        )

        if ProviderRetryExhaustedBeforePayloadError.matches_receipt(chunk):
            raise ProviderRetryExhaustedBeforePayloadError(chunk)

    def _handle_stream_error_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """stream_error 이벤트를 SSE로 변환."""
        self._raise_retryable_provider_exhaustion(chunk)
        error_msg = chunk.get("error", "Unknown streaming error")
        partial_preserved = chunk.get("partial_output_preserved", False)
        chunks_received = chunk.get("chunks_received", 0)
        emitted_payload_count = chunk.get("emitted_payload_count")

        diagnostic = {
            "error": error_msg,
            "partial_output_preserved": bool(partial_preserved),
            "chunks_received": chunks_received,
            "emitted_payload_count": emitted_payload_count,
            "step": step,
            "processor_name": processor_name,
            "payload_keys": sorted(str(key) for key in chunk.keys()),
        }
        logger.warning("[StreamingHandler] Stream error received: diagnostic=%s", diagnostic)

        passthrough = {
            key: value
            for key, value in chunk.items()
            if key not in {"type", "error", "partial_output_preserved", "chunks_received", "emitted_payload_count"} and value is not None
        }

        # Preserve degraded-stream state in terminal metadata so upper layers
        # can classify partial provider failures as interrupted, not completed.
        stream_error_payload = {
            "error": error_msg,
            "partial_output_preserved": partial_preserved,
            "chunks_received": chunks_received,
            "emitted_payload_count": emitted_payload_count,
            "step": step,
            "processor_name": processor_name,
            **passthrough,
        }
        self.response_metadata["stream_error"] = stream_error_payload
        if chunk.get("generic_function_call_activity_observed") is True:
            self.response_metadata["generic_function_call_activity_observed"] = True
            generic_call_ids = chunk.get("generic_function_call_ids")
            if isinstance(generic_call_ids, list):
                self.response_metadata["generic_function_call_ids"] = list(generic_call_ids)
            generic_diagnostics = chunk.get("generic_function_call_diagnostics")
            if isinstance(generic_diagnostics, dict):
                self.response_metadata["generic_function_call_diagnostics"] = copy.deepcopy(
                    generic_diagnostics
                )
        closed_native_tool_call_ids = self._close_open_native_tool_segments_for_stream_error(
            stream_error=stream_error_payload,
        )
        if closed_native_tool_call_ids:
            logger.warning(
                "[StreamingHandler] Closed %d native tool call(s) after stream_error: %s",
                len(closed_native_tool_call_ids),
                closed_native_tool_call_ids,
            )
        root_diagnostics = {
            key: value
            for key, value in passthrough.items()
            if key in {"openai_response_id", "response_status", "request_id"}
        }
        if root_diagnostics:
            self.response_metadata.update(root_diagnostics)

        return self.sse.create_event(
            "stream_error",
            self._attach_parallel_context(
                {
                    "error": error_msg,
                    "partial_output_preserved": partial_preserved,
                    "chunks_received": chunks_received,
                    "emitted_payload_count": emitted_payload_count,
                    "step": step,
                    "processor_name": processor_name,
                }
            ),
        )

    def _materialize_terminal_stream_error_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """Materialize a receipt after the execution pipeline exhausts outer retry."""

        terminal_chunk = dict(chunk)
        terminal_chunk["execution_pipeline_terminalized"] = True
        # Bypass the retry-control gate exactly once; the outer retry owner has
        # already declined and this is now durable terminal metadata.
        original_raise = self._raise_retryable_provider_exhaustion
        try:
            self._raise_retryable_provider_exhaustion = lambda _chunk: None  # type: ignore[method-assign]
            return self._handle_stream_error_chunk(
                chunk=terminal_chunk,
                step=step,
                processor_name=processor_name,
            )
        finally:
            self._raise_retryable_provider_exhaustion = original_raise  # type: ignore[method-assign]

    def _handle_provider_retry_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any] | str | None:
        """provider_retry 청크를 라이브 전용 SSE로 변환.

        재시도는 아직 실패가 아니다. stream_error 와 달리 이 이벤트는 turn 을 끝내지
        않고, response_metadata 에 degraded 상태를 남기지 않으며, 열려 있는 native
        tool segment 를 닫지 않는다. 순수하게 "지금 다시 시도 중"이라는 라이브 표시다.
        """
        payload = {
            "reason": chunk.get("reason"),
            "attempt": chunk.get("attempt"),
            "limit": chunk.get("limit"),
            "delay_seconds": chunk.get("delay_seconds"),
            "error_type": chunk.get("error_type"),
            "provider_error_code": chunk.get("provider_error_code"),
            "step": step,
            "processor_name": processor_name,
        }
        logger.warning("[StreamingHandler] Provider retry scheduled: diagnostic=%s", payload)
        return self.sse.create_event("provider_retry", self._attach_parallel_context(payload))

    def _handle_response_metadata_chunk(self, *, chunk: dict[str, Any]) -> None:
        """response_metadata 청크를 저장."""
        if not isinstance(chunk, dict):
            return

        openai_response_id = chunk.get("openai_response_id")
        if openai_response_id:
            self.response_metadata["openai_response_id"] = openai_response_id
            logger.info("[StreamingHandler] ✅ Stored OpenAI response_id: %s", openai_response_id)

        usage = chunk.get("usage")
        usage_data = usage if isinstance(usage, dict) else {}
        normalized_usage = normalize_usage_payload(usage_data)
        merged_usage = merge_usage_snapshots(self.response_metadata.get("usage"), normalized_usage)
        if merged_usage:
            self.response_metadata["usage"] = merged_usage
            billing_payload = build_token_billing_payload(
                usage=merged_usage,
                token_usage=None,
                provider=self._active_provider,
                model_name=self._active_model_name,
                scope="response",
            )
            if isinstance(billing_payload, dict):
                self.response_metadata["billing"] = billing_payload

        # Provider-specific metadata passthrough (e.g., anthropic_assistant_blocks)
        passthrough = {
            key: value
            for key, value in chunk.items()
            if key not in {"type", "openai_response_id", "usage"} and value is not None
        }
        if passthrough:
            self.response_metadata.update(passthrough)
