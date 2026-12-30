"""Main streaming loop for StreamingHandler."""

from __future__ import annotations

from contextlib import aclosing
import logging
from kait_os_main.core.llm_direct.base import stream_lifetime
from kait_os_main.core.llm_direct.stream_admission import StreamAdmission, supports_stream_admission
import time
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.terminal_finality import provider_response_successful_terminal
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.execution.metering import metered_call, prompt_tokens_estimate
from kait_os_main.schemas.message import Message

from ..core.constants import (
    _CHUNK_TEXT,
    _SEGMENT_CONTENT,
    _SSE_PROCESSOR_END,
    _SSE_REASONING_END,
)

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")
_STREAM_GAP_SAMPLE_LIMIT = 4096


def _percentile_ms(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    sorted_samples = sorted(samples)
    index = min(len(sorted_samples) - 1, max(0, int(round((len(sorted_samples) - 1) * percentile))))
    return round(sorted_samples[index], 3)


def _provider_queue_wait_ms_from_metadata(metadata: Any) -> float | None:
    if not isinstance(metadata, dict):
        return None
    candidates = [metadata]
    provider_concurrency = metadata.get("provider_concurrency")
    if isinstance(provider_concurrency, dict):
        candidates.append(provider_concurrency)
    for candidate in candidates:
        queue_wait_ms = candidate.get("provider_queue_wait_ms")
        if isinstance(queue_wait_ms, (int, float)):
            return round(max(0.0, float(queue_wait_ms)), 3)
        queue_wait_seconds = candidate.get("queue_wait_seconds")
        if isinstance(queue_wait_seconds, (int, float)):
            return round(max(0.0, float(queue_wait_seconds)) * 1000, 3)
    return None


# A degenerate reasoning stream repeats one short phrase far past any useful
# length. Measured 2026-12-22: 80,798 chunks over 11 minutes on a 648-token
# input, ended only because the Owner cancelled it. The provider applies no
# ceiling of its own when max_tokens is unset, so the consumer has to cut the
# call. This detects the loop only; it never edits or dedupes reasoning text,
# which stays append-only model output.
_REASONING_REPEAT_WINDOW_CHARS = 2048
_REASONING_REPEAT_MIN_CHARS = 320
_REASONING_REPEAT_MAX_PERIOD_CHARS = 160
_REASONING_REPEAT_MIN_REPEATS = 8
_REASONING_REPEAT_CHECK_STRIDE = 256


def _reasoning_repetition_detected(text: str) -> int | None:
    """Return the repeating period length when the reasoning tail is a loop."""

    if len(text) < _REASONING_REPEAT_MIN_CHARS:
        return None
    for size in (
        _REASONING_REPEAT_MIN_CHARS,
        _REASONING_REPEAT_MIN_CHARS * 2,
        _REASONING_REPEAT_WINDOW_CHARS,
    ):
        if len(text) < size:
            continue
        segment = text[-size:]
        # Any substring of a p-periodic string is p-periodic, so the tail
        # window does not need to be a whole multiple of the period. A
        # doubled-string search would miss that and must not be used here.
        max_period = min(
            _REASONING_REPEAT_MAX_PERIOD_CHARS,
            size // _REASONING_REPEAT_MIN_REPEATS,
        )
        for period in range(1, max_period + 1):
            if segment[period:] != segment[:-period]:
                continue
            if not any(ch.isalnum() for ch in segment[:period]):
                continue
            return period
    return None


class StreamingLoopMixin:
    @staticmethod
    def _merge_stream_delta(
        current_text: str,
        incoming_text: str,
        *,
        min_overlap: int = 16,
    ) -> tuple[str, str]:
        """Normalize snapshot-like stream chunks and return delta."""
        if not incoming_text:
            return "", current_text or ""
        if not current_text:
            return incoming_text, incoming_text
        if incoming_text == current_text:
            return "", current_text

        if incoming_text.startswith(current_text):
            delta = incoming_text[len(current_text) :]
            return delta, incoming_text

        # Snapshot-like providers may occasionally replay an older/shorter prefix
        # after a longer visible reasoning snapshot. Treat it as stale, not as a
        # fresh delta, regardless of min_overlap so short CJK/word fragments do
        # not duplicate in live thinking projection.
        if current_text.startswith(incoming_text):
            return "", current_text

        if len(incoming_text) >= min_overlap and current_text.endswith(incoming_text):
            return "", current_text

        # Deliberately no fuzzy tail/head substring scan here. A sliding-window match only tells
        # us two spans of text are byte-identical for `size` characters -- it cannot tell us
        # WHY, and reasoning/thinking streams routinely contain independently-generated passages
        # that share vocabulary (the same short input being re-explained) without one being a
        # genuine continuation of the other. Accepting the largest coincidental match and slicing
        # incoming_text at that point silently drops whatever came before it (never shown) and
        # glues whatever comes after directly onto the buffer with no word-boundary awareness --
        # this is what produced "meaninghihello"/"It'shihi"-style corruption: real content deleted
        # and remaining fragments jammed together mid-word. Only the exact, unambiguous relationships
        # above (identical / clean prefix growth / stale prefix replay / exact suffix echo) are safe
        # to dedupe automatically. Anything else is treated as independent new content and appended
        # (with a hard paragraph separator, see _resolve_thinking_chunk_separator) -- an occasional
        # extra paragraph break is a far smaller defect than silently corrupting the original text.
        return incoming_text, current_text + incoming_text

    @staticmethod
    def _split_text_chunks(text: str, max_chunk_size: int | None) -> list[str]:
        """Split token text by configured chunk size."""
        if not text:
            return []
        if not isinstance(max_chunk_size, int) or max_chunk_size <= 0:
            return [text]
        if len(text) <= max_chunk_size:
            return [text]
        return [text[i : i + max_chunk_size] for i in range(0, len(text), max_chunk_size)]

    @staticmethod
    def _is_content_delta_chunk(chunk: Any) -> bool:
        return isinstance(chunk, dict) and chunk.get("content_delta") is True

    async def process_streaming_response(
        self,
        llm: Any,
        messages: list[Message],
        processor: Any,
        step: int,
        total_steps: int,
        iteration: int,
        execution_logs: list[dict],
        current_turn_messages: list[Message],
        session_id_str: str,
        save_execution_log_callback: Any,
        multimodal_optimizer: Any = None,
        provider: str = None,
        model_name: str | None = None,
        supports_vision: bool = False,
        has_multimodal_in_history: bool = False,
        debug_messages: bool = False,
        streaming_chunk_size: int | None = None,
        recursion_iteration: int | None = None,
        prompt_snapshot: dict[str, Any] | None = None,
        context_token_trace: dict[str, Any] | None = None,
        tool_binding_trace: dict[str, Any] | None = None,
        overflow_recovery_mode: str | None = None,
        streaming_tool_scheduler: Any | None = None,
    ):
        """스트리밍 응답 처리 (Generator)"""
        _ = multimodal_optimizer, provider, supports_vision, has_multimodal_in_history
        logger.info("[StreamingHandler] Streaming call to LLM for %s", processor.name)
        # ``cognitive_segments`` is turn-scoped so canonical history can preserve
        # every provider/tool occurrence. The assistant message produced by this
        # provider call is response-scoped, however, and may own only the suffix
        # appended after this boundary.
        response_segment_start_index = len(self.cognitive_segments)
        # response_metadata는 단일 LLM 응답 단위로만 유효해야 하므로 iteration 시작 시 초기화합니다.
        self.response_metadata = {}
        self._active_provider = provider if isinstance(provider, str) and provider.strip() else None
        self._active_model_name = model_name if isinstance(model_name, str) and model_name.strip() else None
        self._active_overflow_recovery_mode = (
            overflow_recovery_mode.strip().lower()
            if isinstance(overflow_recovery_mode, str) and overflow_recovery_mode.strip()
            else None
        )

        self._active_prompt_snapshot = prompt_snapshot if isinstance(prompt_snapshot, dict) else None
        self._active_context_token_trace = context_token_trace if isinstance(context_token_trace, dict) else None
        self._active_tool_binding_trace = tool_binding_trace if isinstance(tool_binding_trace, dict) else None
        self._streaming_tool_scheduler = streaming_tool_scheduler

        try:
            if debug_messages or logger.isEnabledFor(logging.DEBUG):
                self._log_messages(messages)

            state = self._init_stream_state()
            async with stream_lifetime(aclosing(self._stream_chunks(
                llm=llm,
                messages=messages,
                processor=processor,
                step=step,
                streaming_chunk_size=streaming_chunk_size,
                recursion_iteration=recursion_iteration,
                context_token_trace=context_token_trace,
                state=state,
            ))) as _owned_stream:
                async for output in _owned_stream:
                    yield output

            if state["is_in_reasoning"]:
                state["is_in_reasoning"] = False
                logger.info("[REASONING] Reasoning finalized for %s", processor.name)
                yield self.sse.create_event(_SSE_REASONING_END, self._attach_parallel_context({"step": step}))

            if step < total_steps:
                yield self.sse.create_event(
                    _SSE_PROCESSOR_END,
                    self._attach_parallel_context(
                        {
                            "step": step,
                            "name": processor.name,
                            "processor_name": processor.name,
                        }
                    ),
                )

            async with stream_lifetime(aclosing(self._yield_streaming_tail(
                gathered=state["gathered"],
                current_content_segment=state["current_content_segment"],
                processor=processor,
                step=step,
                total_steps=total_steps,
                iteration=iteration,
                execution_logs=execution_logs,
                current_turn_messages=current_turn_messages,
                session_id_str=session_id_str,
                save_execution_log_callback=save_execution_log_callback,
                prompt_snapshot=prompt_snapshot,
                context_token_trace=context_token_trace,
                tool_binding_trace=tool_binding_trace,
                response_segment_start_index=response_segment_start_index,
            ))) as _owned_stream:
                async for tail_output in _owned_stream:
                    yield tail_output
        finally:
            self._streaming_tool_scheduler = None
            self._active_prompt_snapshot = None
            self._active_context_token_trace = None
            self._active_tool_binding_trace = None

    def _init_stream_state(self) -> dict[str, Any]:
        return {
            "gathered": {"content": [], "tool_calls": [], "metadata": {}},
            "ai_text": "",
            "is_in_reasoning": False,
            "reasoning_buffer": "",
            "reasoning_boundary_count": 0,
            "current_content_segment": None,
        }

    def _apply_router_updates(self, state: dict[str, Any], updates: dict[str, Any]) -> None:
        for key in (
            "current_content_segment",
            "ai_text",
            "reasoning_buffer",
            "reasoning_boundary_count",
            "is_in_reasoning",
        ):
            if key in updates:
                state[key] = updates[key]

    async def _stream_chunks(
        self,
        *,
        llm: Any,
        messages: list[Message],
        processor: Any,
        step: int,
        streaming_chunk_size: int | None,
        recursion_iteration: int | None,
        state: dict[str, Any],
        context_token_trace: dict[str, Any] | None = None,
    ):
        logger.info(
            "[StreamingHandler] 🔍 Starting stream - LLM type: %s, has astream: %s",
            type(llm).__name__,
            hasattr(llm, "astream"),
        )
        started = time.perf_counter()
        chunk_count = 0
        emitted_event_count = 0
        reasoning_repeat_checked_at = 0
        reasoning_guard_cut = False
        first_chunk_ms: int | None = None
        terminal_status = "completed"
        last_chunk_received_at: float | None = None
        provider_inter_chunk_gap_samples: list[float] = []
        provider_inter_chunk_gap_ms_max = 0.0
        backend_stream_handler_process_ms_total = 0.0
        backend_stream_handler_process_ms_max = 0.0
        backend_stream_handler_process_ms_samples: list[float] = []
        emit_execution_trace(
            "llm.streaming_handler.chunks_started",
            processor_id=str(getattr(processor, "processor_id", "") or "") or None,
            processor_name=getattr(processor, "name", None),
            step=step,
            recursion_iteration=recursion_iteration,
            llm_type=type(llm).__name__,
            has_astream=hasattr(llm, "astream"),
            provider=getattr(self, "_active_provider", None),
            model=getattr(self, "_active_model_name", None),
            overflow_recovery_mode=getattr(self, "_active_overflow_recovery_mode", None),
        )

        # The metered window has to sit HERE, around the invocation itself, not
        # around this generator's consumption in the caller. Both are correct at
        # runtime, but only this one is visible to the coverage gate — and a gate
        # that cannot see the call it is guarding is not a gate.
        async with metered_call(
            processor=processor,
            llm=llm,
            provider=getattr(self, "_active_provider", None),
            model=getattr(self, "_active_model_name", None),
            prompt_tokens_estimate=prompt_tokens_estimate(context_token_trace),
            step=step,
            logical_iteration=recursion_iteration or 0,
        ) as metered:
            stream_options = {}
            if supports_stream_admission(llm, messages):
                stream_options["_admission"] = StreamAdmission(
                    metered.transport_started, llm=llm, messages=messages,
                    recover=self._active_overflow_recovery_mode == "compaction",
                )
            else:
                await metered.transport_started()
            call_start = time.time_ns() // 1_000_000
            exhausted = False
            try:
                async with stream_lifetime(aclosing(llm.astream(messages, **stream_options))) as _owned_stream:
                    async for chunk in _owned_stream:
                        chunk_received_at = time.perf_counter()
                        if last_chunk_received_at is not None:
                            provider_gap_ms = max(0.0, (chunk_received_at - last_chunk_received_at) * 1000)
                            provider_inter_chunk_gap_ms_max = max(provider_inter_chunk_gap_ms_max, provider_gap_ms)
                            if len(provider_inter_chunk_gap_samples) < _STREAM_GAP_SAMPLE_LIMIT:
                                provider_inter_chunk_gap_samples.append(provider_gap_ms)
                        last_chunk_received_at = chunk_received_at
                        chunk_count += 1
                        if first_chunk_ms is None:
                            first_chunk_ms = int((time.perf_counter() - started) * 1000)
                            emit_execution_trace(
                                "llm.streaming_handler.first_chunk",
                                processor_id=str(getattr(processor, "processor_id", "") or "") or None,
                                processor_name=getattr(processor, "name", None),
                                step=step,
                                recursion_iteration=recursion_iteration,
                                chunk_index=chunk_count,
                                first_chunk_ms=first_chunk_ms,
                                chunk_type=type(chunk).__name__,
                                is_dict=isinstance(chunk, dict),
                                is_string=isinstance(chunk, str),
                            )
                        logger.debug(
                            "[StreamingHandler] RAW CHUNK: type=%s, is_dict=%s",
                            type(chunk).__name__,
                            isinstance(chunk, dict),
                        )

                        # [FIX] string chunk (pre-formatted SSE or plain text) normalization
                        if isinstance(chunk, str):
                            if chunk.startswith("data: ") or chunk.startswith("{"):
                                logger.debug("[StreamingHandler] Passing through pre-formatted SSE event")
                                process_ms = max(0.0, (time.perf_counter() - chunk_received_at) * 1000)
                                backend_stream_handler_process_ms_total += process_ms
                                backend_stream_handler_process_ms_max = max(backend_stream_handler_process_ms_max, process_ms)
                                if len(backend_stream_handler_process_ms_samples) < _STREAM_GAP_SAMPLE_LIMIT:
                                    backend_stream_handler_process_ms_samples.append(process_ms)
                                emitted_event_count += 1
                                yield chunk
                                continue
                            # If it's a plain string, treat it as a content-type dictionary for unified routing.
                            chunk = {"type": "content", "content": chunk, "content_delta": True}

                        handled, routed_events = self._route_chunk(
                            chunk=chunk,
                            step=step,
                            processor_name=processor.name,
                            recursion_iteration=recursion_iteration,
                            state=state,
                        )
                        reasoning_buffer = state.get("reasoning_buffer") or ""
                        if len(reasoning_buffer) < reasoning_repeat_checked_at:
                            reasoning_repeat_checked_at = 0
                        if (
                            len(reasoning_buffer)
                            >= reasoning_repeat_checked_at + _REASONING_REPEAT_CHECK_STRIDE
                        ):
                            reasoning_repeat_checked_at = len(reasoning_buffer)
                            repeat_period = _reasoning_repetition_detected(reasoning_buffer)
                            if repeat_period is not None:
                                reasoning_guard_cut = True
                                terminal_status = "partial"
                                self.response_metadata["stream_error"] = {
                                    "error": "reasoning_repetition_guard",
                                    "partial_output_preserved": True,
                                    "chunks_received": chunk_count,
                                    "emitted_payload_count": emitted_event_count,
                                    "step": step,
                                    "processor_name": processor.name,
                                    "reasoning_repeat_period_chars": repeat_period,
                                    "reasoning_chars": len(reasoning_buffer),
                                }
                                emit_execution_trace(
                                    "llm.streaming_handler.reasoning_repetition_cutoff",
                                    status="warning",
                                    processor_id=str(getattr(processor, "processor_id", "") or "") or None,
                                    processor_name=processor.name,
                                    step=step,
                                    recursion_iteration=recursion_iteration,
                                    reasoning_repeat_period_chars=repeat_period,
                                    reasoning_chars=len(reasoning_buffer),
                                    chunk_count=chunk_count,
                                    duration_ms=int((time.perf_counter() - started) * 1000),
                                )
                                break
                        if handled:
                            process_ms = max(0.0, (time.perf_counter() - chunk_received_at) * 1000)
                            backend_stream_handler_process_ms_total += process_ms
                            backend_stream_handler_process_ms_max = max(backend_stream_handler_process_ms_max, process_ms)
                            if len(backend_stream_handler_process_ms_samples) < _STREAM_GAP_SAMPLE_LIMIT:
                                backend_stream_handler_process_ms_samples.append(process_ms)
                            for event in routed_events:
                                emitted_event_count += 1
                                yield event
                            continue

                        plain_events = self._handle_plain_content_chunk(
                            chunk=chunk,
                            step=step,
                            processor_name=processor.name,
                            streaming_chunk_size=streaming_chunk_size,
                            state=state,
                        )
                        process_ms = max(0.0, (time.perf_counter() - chunk_received_at) * 1000)
                        backend_stream_handler_process_ms_total += process_ms
                        backend_stream_handler_process_ms_max = max(backend_stream_handler_process_ms_max, process_ms)
                        if len(backend_stream_handler_process_ms_samples) < _STREAM_GAP_SAMPLE_LIMIT:
                            backend_stream_handler_process_ms_samples.append(process_ms)
                        for event in plain_events:
                            emitted_event_count += 1
                            yield event
                if not reasoning_guard_cut:
                    exhausted = True
                response_status = str((self.response_metadata or {}).get("response_status") or "").strip()
                stream_error = (self.response_metadata or {}).get("stream_error")
                if (
                    response_status
                    and provider_response_successful_terminal(response_status)
                    and not (isinstance(stream_error, dict) and stream_error)
                ):
                    # A provider cutoff that lacks terminal authority must surface a
                    # stream_error before this iterator exhausts. Only a cleanly
                    # exhausted response with an explicit success status may
                    # supersede an older attempt's degraded-stream receipt.
                    confirmed_response_id = str(
                        (self.response_metadata or {}).get("openai_response_id")
                        or (self.response_metadata or {}).get("response_id")
                        or ""
                    ).strip()
                    if confirmed_response_id:
                        self.response_metadata["response_completion_confirmed"] = True
                        self.response_metadata["response_completion_confirmed_response_id"] = confirmed_response_id
                metered.observe_usage(
                    (self.response_metadata or {}).get("usage"),
                    response_model=getattr(self, "_active_model_name", None),
                )
            except Exception as exc:
                terminal_status = "error"
                emit_execution_trace(
                    "llm.streaming_handler.chunks_exception",
                    status="error",
                    processor_id=str(getattr(processor, "processor_id", "") or "") or None,
                    processor_name=getattr(processor, "name", None),
                    step=step,
                    recursion_iteration=recursion_iteration,
                    chunk_count=chunk_count,
                    emitted_event_count=emitted_event_count,
                    first_chunk_ms=first_chunk_ms,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                raise
            finally:
                from kait_os_main.core.common.observability.cache_events import invocation

                invocation(messages, processor, getattr(self, "_active_provider", None), getattr(self, "_active_model_name", None),
                           recursion_iteration or 0, self.response_metadata, started=call_start,
                           completed=exhausted and terminal_status == "completed", mode="stream")
                # media_chunk_handlers merges usage into response_metadata as the
                # provider reports it, so this is populated even for a stream that
                # ended early or was abandoned by its consumer. Handing it over as a
                # PARTIAL observation is what makes such a call settle on what was
                # actually used instead of on the reserved ceiling; a seal recorded
                # above on the normal path takes precedence over it.
                metered.observe_usage(
                    (self.response_metadata or {}).get("usage"), partial=True
                )
                emit_execution_trace(
                    "llm.streaming_handler.chunks_finished",
                    status=terminal_status,
                    processor_id=str(getattr(processor, "processor_id", "") or "") or None,
                    processor_name=getattr(processor, "name", None),
                    step=step,
                    recursion_iteration=recursion_iteration,
                    chunk_count=chunk_count,
                    emitted_event_count=emitted_event_count,
                    first_chunk_ms=first_chunk_ms,
                    provider_chunk_count=chunk_count,
                    provider_first_chunk_ms=first_chunk_ms,
                    provider_inter_chunk_gap_ms_p50=_percentile_ms(provider_inter_chunk_gap_samples, 0.50),
                    provider_inter_chunk_gap_ms_p95=_percentile_ms(provider_inter_chunk_gap_samples, 0.95),
                    provider_inter_chunk_gap_ms_max=round(provider_inter_chunk_gap_ms_max, 3),
                    provider_inter_chunk_gap_sample_count=len(provider_inter_chunk_gap_samples),
                    provider_queue_wait_ms=_provider_queue_wait_ms_from_metadata(getattr(self, "response_metadata", None)),
                    backend_stream_handler_process_ms_total=round(backend_stream_handler_process_ms_total, 3),
                    backend_stream_handler_process_ms_p95=_percentile_ms(backend_stream_handler_process_ms_samples, 0.95),
                    backend_stream_handler_process_ms_max=round(backend_stream_handler_process_ms_max, 3),
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )

    def _route_chunk(
        self,
        *,
        chunk: Any,
        step: int,
        processor_name: str | None,
        recursion_iteration: int | None,
        state: dict[str, Any],
    ) -> tuple[bool, list[Any]]:
        from .chunk_router import (
            route_main_dict_chunk,
            route_pre_dict_chunk,
            route_thinking_chunk,
        )

        if isinstance(chunk, dict):
            pre = route_pre_dict_chunk(
                handler=self,
                chunk=chunk,
                step=step,
                processor_name=processor_name,
                recursion_iteration=recursion_iteration,
                current_content_segment=state["current_content_segment"],
            )
            if pre.handled:
                self._apply_router_updates(state, pre.updates)
                return True, pre.events

        thinking = route_thinking_chunk(
            handler=self,
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            gathered=state["gathered"],
            is_in_reasoning=state["is_in_reasoning"],
            reasoning_buffer=state["reasoning_buffer"],
            reasoning_boundary_count=state["reasoning_boundary_count"],
        )
        if thinking.handled:
            self._apply_router_updates(state, thinking.updates)
            return True, thinking.events

        if isinstance(chunk, dict):
            main = route_main_dict_chunk(
                handler=self,
                chunk=chunk,
                step=step,
                processor_name=processor_name,
                recursion_iteration=recursion_iteration,
                gathered=state["gathered"],
                current_content_segment=state["current_content_segment"],
                ai_text=state["ai_text"],
            )
            if main.handled:
                self._apply_router_updates(state, main.updates)
                return True, main.events

        return False, []

    def _handle_plain_content_chunk(
        self,
        *,
        chunk: Any,
        step: int,
        processor_name: str | None,
        streaming_chunk_size: int | None,
        state: dict[str, Any],
    ) -> list[Any]:
        events: list[Any] = []
        main_content_value = chunk.content if hasattr(chunk, "content") and chunk.content else ""
        main_content = main_content_value if isinstance(main_content_value, str) else extract_text(main_content_value)
        if not main_content:
            # [FIX] Preserve stream_error and other dict fields if present in non-standard chunks
            if isinstance(chunk, dict):
                from .chunk_router import route_pre_dict_chunk
                pre = route_pre_dict_chunk(
                    handler=self,
                    chunk=chunk,
                    step=step,
                    processor_name=processor_name,
                    recursion_iteration=None,
                    current_content_segment=state["current_content_segment"],
                )
                if pre.handled:
                    self._apply_router_updates(state, pre.updates)
                    return pre.events
            return events

        if state["is_in_reasoning"]:
            state["is_in_reasoning"] = False
            logger.info("[REASONING] Reasoning ended for %s", processor_name)
            events.append(self.sse.create_event(_SSE_REASONING_END, self._attach_parallel_context({"step": step})))

        if self._is_content_delta_chunk(chunk):
            delta_text = main_content
            next_text = state["ai_text"] + delta_text
        else:
            delta_text, next_text = self._merge_stream_delta(state["ai_text"], main_content)
        state["ai_text"] = next_text
        if not delta_text:
            return events

        for token_piece in self._split_text_chunks(delta_text, streaming_chunk_size):
            if self._should_capture(_SEGMENT_CONTENT):
                state["current_content_segment"] = self._append_or_extend_content_segment(
                    current_segment=state["current_content_segment"],
                    token_piece=token_piece,
                    step=step,
                    processor_name=processor_name,
                )

            segment_context = self.segment_context if isinstance(self.segment_context, dict) else {}
            events.append(
                self.sse.create_llm_token_text_delta_event(
                    step=step,
                    text=token_piece,
                    processor_name=processor_name,
                    group_id=segment_context.get("group_id"),
                    node_id=segment_context.get("node_id"),
                )
            )

        return events

    def _append_or_extend_content_segment(
        self,
        *,
        current_segment: dict[str, Any] | None,
        token_piece: str,
        step: int,
        processor_name: str | None,
    ) -> dict[str, Any]:
        if current_segment is None or current_segment.get("isClosed"):
            current_segment = {
                "type": _SEGMENT_CONTENT,
                "text": token_piece,
                "timestamp": utc_now_iso(),
                "isClosed": False,
                "step": step,
                "processor_name": processor_name,
            }
            self._append_cognitive_segment(current_segment)
            return current_segment

        current_segment["text"] += token_piece
        return current_segment
