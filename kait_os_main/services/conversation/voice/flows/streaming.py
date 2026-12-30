"""Mixin providing end-to-end TTS streaming orchestration."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from fastapi import BackgroundTasks, HTTPException

from kait_os_main.core.common.observability.voice import emit_voice_observation
from kait_os_main.schemas.conversation import ConversationTurnRequest

from ..execution import VoiceTTSSynthesisMixin, VoiceTextStreamingMixin
from ..runtime import finalize_playback, register_playback
from .streaming_runtime import VoiceObservationBinding, VoiceStreamProgress, record_stream_metric

logger = logging.getLogger(__name__)


class VoiceTTSStreamingMixin(VoiceTextStreamingMixin, VoiceTTSSynthesisMixin):
    """Conversation stream -> sentence queue -> TTS payload pipeline."""

    async def stream_with_tts(
        self,
        request: ConversationTurnRequest,
        background_tasks: BackgroundTasks,
        playback_id: str | None = None,
        transport: str = "http",
        interrupt_mode: str = "save",
        stt_latency_ms: float | None = None,
        turn_started_at: float | None = None,
        tts_engine_name: str | None = None,
        tts_voice_name: str | None = None,
        tts_api_key: str | None = None,
        tts_base_url: str | None = None,
        tts_model: str | None = None,
        on_stream_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        capture_id: str | None = None,
        turn_id: str | None = None,
    ) -> AsyncGenerator[bytes, None]:
        from kait_os_main.services.conversation.conversation_service import ConversationService

        turn_start_monotonic = turn_started_at if turn_started_at is not None else time.perf_counter()
        tts_pipeline_start = time.perf_counter()
        progress = VoiceStreamProgress()
        observation = VoiceObservationBinding(
            capture_id=capture_id,
            turn_id=turn_id,
            playback_id=playback_id,
            transport=transport,
            user_id=str(self.user_id),
            session_id=str(request.session_id) if request.session_id else None,
            ai_instance_id=str(request.ai_instance_id) if request.ai_instance_id else None,
            attempt_started_monotonic_ns=int(turn_start_monotonic * 1_000_000_000),
        )

        with observation.scope():
            tts = await self._resolve_tts_provider(
                tts_engine_name=tts_engine_name,
                tts_voice_name=tts_voice_name,
                tts_api_key=tts_api_key,
                tts_base_url=tts_base_url,
                tts_model=tts_model,
            )
            resolved_engine = self._resolve_engine_name(tts, tts_engine_name)
            await self._initialize_playback(
                playback_id=playback_id,
                request=request,
                capture_id=capture_id,
                turn_id=turn_id,
                transport=transport,
            )
            service = ConversationService(
                db=None if self.unit_of_work is not None else self.db,
                user=self.user,
                unit_of_work=self.unit_of_work,
            )
            sentence_queue: asyncio.Queue[tuple[str, bool] | None] = asyncio.Queue()
            producer_task = asyncio.create_task(
                self._produce_sentences(
                    service=service,
                    request=request,
                    background_tasks=background_tasks,
                    sentence_queue=sentence_queue,
                    resolved_engine=resolved_engine,
                    interrupt_mode=interrupt_mode,
                    on_stream_event=on_stream_event,
                )
            )
            async for payload in self._stream_observed_tts(
                observation=observation,
                request=request,
                tts=tts,
                sentence_queue=sentence_queue,
                producer_task=producer_task,
                resolved_engine=resolved_engine,
                tts_voice_name=tts_voice_name,
                tts_model=tts_model,
                playback_id=playback_id,
                transport=transport,
                stt_latency_ms=stt_latency_ms,
                tts_pipeline_start=tts_pipeline_start,
                turn_start_monotonic=turn_start_monotonic,
                progress=progress,
            ):
                yield payload

    async def _stream_observed_tts(
        self,
        *,
        observation: VoiceObservationBinding,
        request: ConversationTurnRequest,
        tts: Any,
        sentence_queue: asyncio.Queue[tuple[str, bool] | None],
        producer_task: asyncio.Task,
        resolved_engine: str,
        tts_voice_name: str | None,
        tts_model: str | None,
        playback_id: str | None,
        transport: str,
        stt_latency_ms: float | None,
        tts_pipeline_start: float,
        turn_start_monotonic: float,
        progress: VoiceStreamProgress,
    ) -> AsyncGenerator[bytes, None]:
        metric_status = "completed"
        completion_ratio: float | None = None
        with observation.scope():
            try:
                async for payload in self._stream_tts_payloads(
                    tts=tts,
                    sentence_queue=sentence_queue,
                    resolved_engine=resolved_engine,
                    tts_voice_name=tts_voice_name,
                    playback_id=playback_id,
                    turn_start_monotonic=turn_start_monotonic,
                    progress=progress,
                ):
                    yield payload
                await finalize_playback(
                    playback_id=playback_id,
                    full_text_parts=progress.full_text_parts,
                    full_spoken_text_parts=progress.full_spoken_text_parts,
                )
                completion_ratio = 1.0
            except asyncio.CancelledError:
                metric_status = "cancelled"
                raise
            except Exception as exc:
                metric_status = "failed"
                logger.error(
                    "[VoiceTTS] TTS streaming failed: user_id=%s session_id=%s ai_instance_id=%s engine=%s model=%s voice_configured=%s error=%s",
                    self.user_id,
                    request.session_id,
                    request.ai_instance_id,
                    resolved_engine,
                    tts_model or getattr(tts, "model", None),
                    bool(tts_voice_name or getattr(tts, "default_voice", None)),
                    exc,
                    exc_info=True,
                )
                raise
            finally:
                await self._finalize_producer_task(producer_task)
                await record_stream_metric(
                    user_id=self.user_id,
                    request=request,
                    progress=progress,
                    transport=transport,
                    status=metric_status,
                    stt_latency_ms=stt_latency_ms,
                    tts_pipeline_start=tts_pipeline_start,
                    turn_start_monotonic=turn_start_monotonic,
                    completion_ratio=completion_ratio,
                )

    async def _resolve_tts_provider(
        self,
        *,
        tts_engine_name: str | None,
        tts_voice_name: str | None,
        tts_api_key: str | None,
        tts_base_url: str | None,
        tts_model: str | None,
    ) -> Any:
        from kait_os_main.services.llm.tts_service import get_tts_provider_for_user
        try:
            db = self.db
            if db is None:
                async with self._require_unit_of_work().open("voice.tts_provider_load") as provider_db:
                    return await get_tts_provider_for_user(
                        provider_db,
                        self.user_id,
                        engine_name=tts_engine_name,
                        model=tts_model,
                        voice=tts_voice_name,
                        api_key=tts_api_key,
                        base_url=tts_base_url,
                    )
            return await get_tts_provider_for_user(
                db,
                self.user_id,
                engine_name=tts_engine_name,
                model=tts_model,
                voice=tts_voice_name,
                api_key=tts_api_key,
                base_url=tts_base_url,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    @staticmethod
    def _resolve_engine_name(tts: Any, configured_engine: str | None) -> str:
        resolved_engine = (configured_engine or "").strip().lower()
        if resolved_engine:
            return resolved_engine
        if "gemini" in tts.__class__.__name__.lower():
            return "gemini"
        return ""

    async def _initialize_playback(
        self,
        *,
        playback_id: str | None,
        request: ConversationTurnRequest,
        capture_id: str | None,
        turn_id: str | None,
        transport: str,
    ) -> None:
        if not playback_id:
            return

        await register_playback(
            playback_id=playback_id,
            session_id=request.session_id,
            ai_instance_id=request.ai_instance_id,
            user_id=self.user_id,
            capture_id=capture_id,
            turn_id=turn_id,
            transport=transport,
        )

    async def _produce_sentences(
        self,
        *,
        service: Any,
        request: ConversationTurnRequest,
        background_tasks: BackgroundTasks,
        sentence_queue: asyncio.Queue[tuple[str, bool] | None],
        resolved_engine: str,
        interrupt_mode: str,
        on_stream_event: Callable[[dict[str, Any]], Awaitable[None]] | None,
    ) -> None:
        text_buffer = ""
        has_stream_tokens = False
        has_any_text_fragment = False
        last_emit_at = time.perf_counter()

        try:
            emit_voice_observation(
                "conversation.turn.started",
                once_key="conversation.turn.started",
                observation_layer=2,
                observation_owner="services.conversation",
                input_type="voice",
            )
            async for event in service.stream_turn(
                request,
                background_tasks,
                interrupt_mode=interrupt_mode,
            ):
                parsed = self._parse_stream_event(event)
                if not parsed:
                    continue

                if on_stream_event is not None:
                    await self._emit_stream_event(on_stream_event, parsed)

                event_type = str(parsed.get("event") or "")
                fragment = self._extract_text_fragment(
                    parsed,
                    has_stream_tokens=has_stream_tokens,
                    has_any_text_fragment=has_any_text_fragment,
                )
                if event_type == "llm_token" and fragment:
                    has_stream_tokens = True

                if fragment:
                    emit_voice_observation(
                        "llm.first_text_fragment",
                        once_key="llm.first_text_fragment",
                        observation_layer=2,
                        observation_owner="services.conversation.voice",
                        source_event=event_type or "unknown",
                        fragment_char_count=len(fragment),
                    )
                    has_any_text_fragment = True
                    text_buffer += fragment
                    text_buffer, emitted = await self._emit_ready_chunks(
                        text_buffer=text_buffer,
                        sentence_queue=sentence_queue,
                        resolved_engine=resolved_engine,
                        last_emit_at=last_emit_at,
                    )
                    if emitted:
                        emit_voice_observation(
                            "tts.text_segment.first_enqueued",
                            once_key="tts.text_segment.first_enqueued",
                            observation_layer=2,
                            observation_owner="services.conversation.voice",
                            enqueue_reason="stream_boundary",
                        )
                        last_emit_at = time.perf_counter()
                    continue

                if text_buffer.strip() and self._should_force_flush(event_type):
                    forced_chunk, text_buffer = self._force_flush_text_buffer(text_buffer)
                    if forced_chunk:
                        await sentence_queue.put((forced_chunk, True))
                        emit_voice_observation(
                            "tts.text_segment.first_enqueued",
                            once_key="tts.text_segment.first_enqueued",
                            observation_layer=2,
                            observation_owner="services.conversation.voice",
                            enqueue_reason="forced_flush",
                        )
                        last_emit_at = time.perf_counter()

            if text_buffer.strip():
                await sentence_queue.put((text_buffer, False))
                emit_voice_observation(
                    "tts.text_segment.first_enqueued",
                    once_key="tts.text_segment.first_enqueued",
                    observation_layer=2,
                    observation_owner="services.conversation.voice",
                    enqueue_reason="terminal_flush",
                )
        finally:
            await sentence_queue.put(None)

    async def _stream_tts_payloads(
        self,
        *,
        tts: Any,
        sentence_queue: asyncio.Queue[tuple[str, bool] | None],
        resolved_engine: str,
        tts_voice_name: str | None,
        playback_id: str | None,
        turn_start_monotonic: float,
        progress: VoiceStreamProgress,
    ) -> AsyncGenerator[bytes, None]:
        if resolved_engine == "gemini":
            async for payload in self._stream_gemini_batch(
                tts=tts,
                sentence_queue=sentence_queue,
                tts_voice_name=tts_voice_name,
                playback_id=playback_id,
                turn_start_monotonic=turn_start_monotonic,
                progress=progress,
            ):
                yield payload
            return

        async for payload in self._stream_standard_segments(
            tts=tts,
            sentence_queue=sentence_queue,
            tts_voice_name=tts_voice_name,
            playback_id=playback_id,
            turn_start_monotonic=turn_start_monotonic,
            progress=progress,
        ):
            yield payload

    async def _stream_gemini_batch(
        self,
        *,
        tts: Any,
        sentence_queue: asyncio.Queue[tuple[str, bool] | None],
        tts_voice_name: str | None,
        playback_id: str | None,
        turn_start_monotonic: float,
        progress: VoiceStreamProgress,
    ) -> AsyncGenerator[bytes, None]:
        logger.info("[TTS] Using batch mode for Gemini TTS (rate limit optimization)")
        batch_sentences: list[str] = []

        while True:
            queued = await sentence_queue.get()
            if queued is None:
                break
            sentence, is_preemptive = queued
            batch_sentences.append(sentence)
            if is_preemptive:
                progress.preemptive_segment_count += 1

        if not batch_sentences:
            return

        full_text = "".join(batch_sentences).strip()
        logger.info("[TTS] Gemini batch: %s sentences, %s chars", len(batch_sentences), len(full_text))

        spoken_text = self._normalize_speech_text(full_text)
        segment_id = self._build_segment_id(playback_id=playback_id, segment_index=0)
        async for payload in self._synthesize_sentence_chunks(
            tts,
            full_text,
            tts_voice_name,
            segment_id=segment_id,
            segment_index=0,
            is_preemptive=False,
            spoken_text=spoken_text,
        ):
            progress.mark_first_audio(turn_start_monotonic)
            yield payload

        progress.segment_count += 1
        progress.full_text_parts.append(full_text)
        progress.full_spoken_text_parts.append(spoken_text)
        await self._record_playback_segment(
            playback_id=playback_id,
            segment_id=segment_id,
            segment_index=0,
            text=full_text,
            spoken_text=spoken_text,
        )

    async def _stream_standard_segments(
        self,
        *,
        tts: Any,
        sentence_queue: asyncio.Queue[tuple[str, bool] | None],
        tts_voice_name: str | None,
        playback_id: str | None,
        turn_start_monotonic: float,
        progress: VoiceStreamProgress,
    ) -> AsyncGenerator[bytes, None]:
        segment_index = 0

        while True:
            queued = await sentence_queue.get()
            if queued is None:
                return

            sentence, is_preemptive = queued
            spoken_text = self._normalize_speech_text(sentence)
            segment_id = self._build_segment_id(playback_id=playback_id, segment_index=segment_index)
            async for payload in self._synthesize_sentence_chunks(
                tts,
                sentence,
                tts_voice_name,
                segment_id=segment_id,
                segment_index=segment_index,
                is_preemptive=is_preemptive,
                spoken_text=spoken_text,
            ):
                progress.mark_first_audio(turn_start_monotonic)
                yield payload

            progress.segment_count += 1
            if is_preemptive:
                progress.preemptive_segment_count += 1
            progress.full_text_parts.append(sentence)
            progress.full_spoken_text_parts.append(spoken_text)
            await self._record_playback_segment(
                playback_id=playback_id,
                segment_id=segment_id,
                segment_index=segment_index,
                text=sentence,
                spoken_text=spoken_text,
            )
            segment_index += 1

    @staticmethod
    async def _finalize_producer_task(producer_task: asyncio.Task) -> None:
        producer_task.cancel()
        try:
            await producer_task
        except asyncio.CancelledError:
            pass


__all__ = ["VoiceTTSStreamingMixin"]
