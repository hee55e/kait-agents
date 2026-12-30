"""Layer 5 TTS provider observation installed without replacing provider identity."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from functools import wraps
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.observability.voice import (
    build_voice_failure_fields,
    emit_voice_observation,
    get_voice_observation_context,
)

from .base import BaseTTSProvider

logger = logging.getLogger(__name__)

_INSTRUMENTED_ATTR = "_kait_tts_observation_installed"

_PROVIDER_BYTE_SEMANTICS: dict[str, dict[str, Any]] = {
    "cosyvoice": {
        "provider_byte_delivery": "callback_queue_or_complete_response",
        "upstream_audio_streaming": None,
        "local_audio_slicing": False,
    },
    "elevenlabs": {
        "provider_byte_delivery": "http_response_stream",
        "upstream_audio_streaming": True,
        "local_audio_slicing": False,
    },
    "gemini": {
        "provider_byte_delivery": "full_response_then_local_slicing",
        "upstream_audio_streaming": False,
        "local_audio_slicing": True,
    },
    "generic": {
        "provider_byte_delivery": "response_iterator_or_buffer",
        "upstream_audio_streaming": None,
        "local_audio_slicing": None,
    },
    "placeholder": {
        "provider_byte_delivery": "local_generation_then_local_slicing",
        "upstream_audio_streaming": False,
        "local_audio_slicing": True,
    },
    "qwen": {
        "provider_byte_delivery": "sse_or_download_stream",
        "upstream_audio_streaming": None,
        "local_audio_slicing": False,
    },
    "qwen_realtime": {
        "provider_byte_delivery": "callback_queue_stream",
        "upstream_audio_streaming": True,
        "local_audio_slicing": False,
    },
}


def _provider_observation_fields(provider_name: str, provider: BaseTTSProvider) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "observation_layer": 5,
        "observation_owner": "core.tts_direct",
        "tts_provider": provider_name,
        "tts_provider_class": provider.__class__.__name__,
    }
    fields.update(_PROVIDER_BYTE_SEMANTICS.get(provider_name, {}))
    model = getattr(provider, "model", None)
    if isinstance(model, str) and model.strip():
        fields["tts_model"] = model.strip()
    return fields


def instrument_tts_provider(provider: BaseTTSProvider, *, provider_name: str) -> BaseTTSProvider:
    """Decorate ``synthesize_stream`` on the original instance and return it.

    A proxy is deliberately not used: conversation synthesis has compatibility
    behavior keyed by ``provider.__class__.__name__``.  The decorator observes
    the first non-empty bytes exposed by the provider contract, not an inferred
    upstream network first-byte clock.
    """

    if bool(getattr(provider, _INSTRUMENTED_ATTR, False)):
        return provider

    canonical_name = str(provider_name or provider.__class__.__name__).strip().lower()
    original = provider.synthesize_stream
    static_fields = _provider_observation_fields(canonical_name, provider)

    @wraps(original)
    async def observed_synthesize_stream(text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        context = get_voice_observation_context()
        if context is None:
            async for chunk in original(text, **kwargs):
                yield chunk
            return

        attempt_id = str(context.fields.get("tts_attempt_id") or uuid4())
        started_ns_raw = context.fields.get("tts_attempt_started_monotonic_ns")
        try:
            started_ns = int(started_ns_raw)
        except (TypeError, ValueError):
            started_ns = time.perf_counter_ns()

        common_fields = dict(static_fields)
        common_fields["tts_attempt_id"] = attempt_id
        chunk_count = 0
        byte_count = 0
        first_bytes_seen = False

        emit_voice_observation(
            "tts.provider.stream_started",
            once_key=f"tts.provider.stream_started:{attempt_id}",
            monotonic_ns=started_ns,
            **common_fields,
        )

        try:
            async for chunk in original(text, **kwargs):
                if chunk:
                    chunk_size = len(chunk)
                    chunk_count += 1
                    byte_count += chunk_size
                    if not first_bytes_seen:
                        first_bytes_seen = True
                        observed_ns = time.perf_counter_ns()
                        emit_voice_observation(
                            "tts.provider.first_bytes",
                            once_key=f"tts.provider.first_bytes:{attempt_id}",
                            monotonic_ns=observed_ns,
                            tts_provider_elapsed_ms=max(0.0, (observed_ns - started_ns) / 1_000_000),
                            audio_payload_bytes=chunk_size,
                            **common_fields,
                        )
                yield chunk
        except asyncio.CancelledError as exc:
            emit_voice_observation(
                "tts.provider.stream_cancelled",
                status="cancelled",
                once_key=f"tts.provider.stream_terminal:{attempt_id}",
                provider_chunk_count=chunk_count,
                provider_audio_bytes=byte_count,
                **build_voice_failure_fields(
                    stage="tts_provider_stream",
                    category="cancelled",
                    safe_code="tts_provider_stream_cancelled",
                    retryable=True,
                    error=exc,
                ),
                **common_fields,
            )
            raise
        except Exception as exc:
            emit_voice_observation(
                "tts.provider.stream_failed",
                status="error",
                once_key=f"tts.provider.stream_terminal:{attempt_id}",
                provider_chunk_count=chunk_count,
                provider_audio_bytes=byte_count,
                **build_voice_failure_fields(
                    stage="tts_provider_stream",
                    category="provider",
                    safe_code="tts_provider_stream_failed",
                    retryable=False,
                    error=exc,
                ),
                **common_fields,
            )
            raise
        else:
            emit_voice_observation(
                "tts.provider.stream_completed",
                once_key=f"tts.provider.stream_terminal:{attempt_id}",
                provider_chunk_count=chunk_count,
                provider_audio_bytes=byte_count,
                provider_emitted_audio=first_bytes_seen,
                **common_fields,
            )

    try:
        provider.synthesize_stream = observed_synthesize_stream  # type: ignore[method-assign]
        setattr(provider, _INSTRUMENTED_ATTR, True)
    except (AttributeError, TypeError):
        logger.warning(
            "TTS provider instance does not allow same-instance observation decoration: provider=%s class=%s",
            canonical_name,
            provider.__class__.__name__,
        )
    return provider


__all__ = ["instrument_tts_provider"]
