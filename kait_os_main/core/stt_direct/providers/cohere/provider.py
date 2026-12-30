"""Cohere Transcribe 2 STT provider (batch multipart only).

Transport contract (verified against Cohere docs, 2026-12-08):
  POST {base_url}/v2/audio/transcriptions   multipart/form-data
  Authorization: Bearer <api key>
  fields: model (required), language (REQUIRED - pass "auto" for detection),
          transcript_mode (verbatim|clean), response_format,
          timestamp_granularities[] (repeatable)

Hard limits that shape this implementation:
  * 25MB maximum upload. A 406s 48kHz stereo WAV is ~78MB, so raw bytes are
    rejected by the API. Cohere consumes 16kHz mono internally, therefore we
    transcode to FLAC 16kHz mono (~6.5MB for that same recording) and split
    only when the encoded payload would still exceed the cap.
  * `language` cannot be omitted. Omitting it is a request error, not a
    default; automatic detection is the literal string "auto".
  * `transcript_mode=clean` returns an error on the first-generation models
    (cohere-transcribe-03-2026, cohere-transcribe-arabic-07-2026), which also
    lack automatic language detection and word timestamps.
  * No streaming, no speaker diarization, no free-form prompt or custom
    vocabulary. Unsupported inputs are reported, never silently upgraded into
    a claim the model cannot honour.
"""

from __future__ import annotations

import io
import logging
import os
from typing import Any

from kait_os_main.core.stt_direct.base import BaseSTTProvider, STTResult

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "https://api.cohere.com"
_TRANSCRIPTIONS_PATH = "/v2/audio/transcriptions"
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_TARGET_RATE = 16000
_DEFAULT_CHUNK_SECONDS = 600.0

_MODEL_2_0 = "cohere-transcribe-2.0"
_MODEL_2_0_NANO = "cohere-transcribe-2.0-nano"
_LEGACY_MODELS = frozenset(
    {
        "cohere-transcribe-03-2026",
        "cohere-transcribe-arabic-07-2026",
    }
)
_MODEL_ALIASES = {
    "2.0": _MODEL_2_0,
    "2": _MODEL_2_0,
    "transcribe-2.0": _MODEL_2_0,
    "cohere-transcribe-2": _MODEL_2_0,
    "nano": _MODEL_2_0_NANO,
    "2.0-nano": _MODEL_2_0_NANO,
    "transcribe-2.0-nano": _MODEL_2_0_NANO,
    "cohere-transcribe-2-nano": _MODEL_2_0_NANO,
}
_SUPPORTED_MODELS = (_MODEL_2_0, _MODEL_2_0_NANO) + tuple(sorted(_LEGACY_MODELS))

_CONTENT_TYPES = {
    "flac": "audio/flac",
    "mp3": "audio/mpeg",
    "mpeg": "audio/mpeg",
    "mpga": "audio/mpeg",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
}


class CohereTranscribeProvider(BaseSTTProvider):
    """Cohere Transcribe 2 batch transcription over the Audio Transcriptions API."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = _MODEL_2_0_NANO,
        language: str | None = None,
        transcript_mode: str | None = None,
        base_url: str | None = None,
        response_format: str | None = None,
        timestamp_granularities: list[str] | str | None = None,
        chunk_seconds: float | None = None,
        timeout: float = 300.0,
    ) -> None:
        """
        Initialize the Cohere Transcribe provider.

        Args:
            api_key: Cohere API key (or COHERE_API_KEY env var).
            model: Cohere Transcribe model id; "nano" is accepted as an alias.
            language: ISO-639-1 code, or "auto" for automatic detection.
            transcript_mode: "verbatim" (as spoken) or "clean" (no disfluencies).
            base_url: API origin; defaults to https://api.cohere.com.
            response_format: "json" or "verbose_json"; inferred per model when unset.
            timestamp_granularities: e.g. ["word"]; Transcribe 2 models only.
            chunk_seconds: Split threshold for long audio; None uses the default.
            timeout: HTTP timeout in seconds for large uploads.
        """
        self._client = None
        self.api_key = (api_key or os.getenv("COHERE_API_KEY") or "").strip() or None
        self.model = self._normalize_model_id(model)
        self.language = language
        self.transcript_mode = transcript_mode
        self.base_url = (base_url or os.getenv("COHERE_BASE_URL") or _DEFAULT_BASE_URL).rstrip("/")
        self.response_format = response_format
        self.timestamp_granularities = timestamp_granularities
        self.chunk_seconds = chunk_seconds
        self.timeout = timeout

    # ------------------------------------------------------------------ models

    @staticmethod
    def _normalize_model_id(model: str | None) -> str:
        normalized = str(model or "").strip().lower()
        if not normalized:
            return _MODEL_2_0_NANO
        if normalized in _MODEL_ALIASES:
            return _MODEL_ALIASES[normalized]
        if normalized in _SUPPORTED_MODELS:
            return normalized
        # Unknown ids are passed through so a future model is not hard-blocked,
        # but the caller is told the id is outside the verified set.
        logger.warning(
            "[CohereSTT] model %r is outside the verified set %s; passing through",
            normalized,
            list(_SUPPORTED_MODELS),
        )
        return normalized

    @staticmethod
    def _is_legacy_model(model: str) -> bool:
        return model in _LEGACY_MODELS

    # ----------------------------------------------------------------- client

    @property
    def client(self):
        """Lazy-init HTTP client."""
        if self._client is None:
            try:
                import httpx
            except ImportError:
                raise ImportError(
                    "httpx package required for CohereTranscribeProvider. Install with: pip install httpx"
                )
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
        return False

    # ------------------------------------------------------------------ params

    def _resolve_language(self, kwargs: dict[str, Any]) -> str:
        raw = kwargs.get("language")
        if raw is None:
            raw = self.language
        normalized = str(raw or "").strip().lower()
        # `language` is a required field; automatic detection is the literal "auto".
        return normalized or "auto"

    def _resolve_transcript_mode(self, kwargs: dict[str, Any], model: str) -> str | None:
        raw = kwargs.get("transcript_mode")
        if raw is None:
            raw = self.transcript_mode
        normalized = str(raw or "").strip().lower()
        if not normalized:
            return None
        if normalized not in {"verbatim", "clean"}:
            raise ValueError(
                f"transcript_mode must be 'verbatim' or 'clean', got {normalized!r}"
            )
        if normalized == "clean" and self._is_legacy_model(model):
            raise ValueError(
                f"{model} does not support transcript_mode=clean; "
                "use verbatim or select cohere-transcribe-2.0"
            )
        return normalized

    def _resolve_response_format(self, kwargs: dict[str, Any], model: str) -> str:
        raw = kwargs.get("response_format")
        if raw is None:
            raw = self.response_format
        configured = str(raw or "").strip().lower()
        if configured:
            return configured
        # verbose_json carries duration/language; legacy models predate it.
        return "json" if self._is_legacy_model(model) else "verbose_json"

    def _resolve_granularities(self, kwargs: dict[str, Any], model: str) -> list[str]:
        raw = kwargs.get("timestamp_granularities")
        if raw is None:
            raw = kwargs.get("timestamp_granularities[]")
        if raw is None:
            raw = self.timestamp_granularities
        if isinstance(raw, str):
            items = [raw.strip().lower()] if raw.strip() else []
        elif isinstance(raw, (list, tuple, set)):
            items = [str(item).strip().lower() for item in raw if str(item).strip()]
        else:
            items = []
        if items and self._is_legacy_model(model):
            raise ValueError(
                f"{model} does not emit word timestamps; "
                "use cohere-transcribe-2.0 or cohere-transcribe-2.0-nano"
            )
        return items

    def _resolve_chunk_seconds(self) -> float:
        try:
            value = float(self.chunk_seconds) if self.chunk_seconds is not None else _DEFAULT_CHUNK_SECONDS
        except (TypeError, ValueError):
            value = _DEFAULT_CHUNK_SECONDS
        return value if value > 0 else _DEFAULT_CHUNK_SECONDS

    # ------------------------------------------------------------------ audio

    @staticmethod
    def _decode_pcm16_mono(audio_bytes: bytes) -> tuple[bytes, float]:
        """Decode any container to raw s16 mono 16kHz PCM."""
        import av

        with av.open(io.BytesIO(audio_bytes)) as container:
            if not container.streams.audio:
                raise ValueError("input has no audio stream")
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=_TARGET_RATE)
            blocks: list[bytes] = []
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    blocks.append(resampled.to_ndarray().tobytes())
            for resampled in resampler.resample(None):
                blocks.append(resampled.to_ndarray().tobytes())

        pcm = b"".join(blocks)
        if not pcm:
            raise ValueError("decoded audio is empty")
        return pcm, len(pcm) / 2 / _TARGET_RATE

    @staticmethod
    def _encode_flac(pcm: bytes) -> bytes:
        """Encode raw s16 mono 16kHz PCM as FLAC."""
        import av
        import numpy as np

        out = io.BytesIO()
        with av.open(out, mode="w", format="flac") as container:
            stream = container.add_stream("flac", rate=_TARGET_RATE)
            stream.layout = "mono"
            array = np.frombuffer(pcm, dtype=np.int16).reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(array, format="s16", layout="mono")
            frame.sample_rate = _TARGET_RATE
            frame.pts = 0
            for packet in stream.encode(frame):
                container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
        return out.getvalue()

    def _prepare_uploads(
        self, audio_bytes: bytes, audio_format: str | None
    ) -> list[tuple[bytes, str, str, float]]:
        """Return [(payload, filename, content_type, start_offset_seconds), ...]."""
        try:
            pcm, duration = self._decode_pcm16_mono(audio_bytes)
        except Exception as exc:  # transcode is best-effort; raw bytes may fit
            logger.warning(
                "[CohereSTT] audio transcode unavailable (%s); sending raw bytes", exc
            )
            if len(audio_bytes) > _MAX_UPLOAD_BYTES:
                raise ValueError(
                    f"audio is {len(audio_bytes)} bytes, above the {_MAX_UPLOAD_BYTES} byte "
                    "Cohere limit, and transcoding is unavailable (install 'av')"
                ) from exc
            suffix = str(audio_format or "wav").strip().lower() or "wav"
            content_type = _CONTENT_TYPES.get(suffix, "application/octet-stream")
            return [(audio_bytes, f"audio.{suffix}", content_type, 0.0)]

        chunk_seconds = self._resolve_chunk_seconds()
        chunk_bytes = max(2, int(chunk_seconds * _TARGET_RATE) * 2)
        uploads: list[tuple[bytes, str, str, float]] = []
        offset = 0.0
        for start in range(0, len(pcm), chunk_bytes):
            piece = pcm[start : start + chunk_bytes]
            encoded = self._encode_flac(piece)
            if len(encoded) > _MAX_UPLOAD_BYTES:
                raise ValueError(
                    f"encoded chunk is {len(encoded)} bytes, above the {_MAX_UPLOAD_BYTES} byte "
                    f"Cohere limit; lower chunk_seconds (currently {chunk_seconds})"
                )
            uploads.append((encoded, "audio.flac", "audio/flac", offset))
            offset += len(piece) / 2 / _TARGET_RATE

        logger.info(
            "[CohereSTT] prepared %d upload(s) from %.2fs audio", len(uploads), duration
        )
        return uploads

    # ------------------------------------------------------------- transcribe

    async def transcribe(self, audio_bytes: bytes, **kwargs: Any) -> STTResult:
        """Transcribe audio using the Cohere Audio Transcriptions API."""
        if not audio_bytes:
            raise ValueError("Cohere STT requires non-empty audio bytes")
        if not self.api_key:
            raise ValueError("COHERE_API_KEY not set; cannot call the Cohere Transcribe API")

        model = self._normalize_model_id(kwargs.get("model") or self.model)
        language = self._resolve_language(kwargs)
        transcript_mode = self._resolve_transcript_mode(kwargs, model)
        response_format = self._resolve_response_format(kwargs, model)
        granularities = self._resolve_granularities(kwargs, model)

        task = str(kwargs.get("task") or "transcription").strip().lower()
        if task == "translation":
            raise ValueError(
                "Cohere Transcribe does not translate; returning untranslated text as a "
                "translation would be wrong. Use task=transcription."
            )

        prompt = kwargs.get("prompt")
        if isinstance(prompt, str) and prompt.strip():
            logger.warning(
                "[CohereSTT] free-form prompt/custom vocabulary is not supported by Cohere "
                "Transcribe; the prompt was not sent"
            )

        uploads = self._prepare_uploads(audio_bytes, kwargs.get("audio_format"))

        texts: list[str] = []
        words: list[dict[str, Any]] = []
        segments: list[dict[str, Any]] = []
        raw_chunks: list[dict[str, Any]] = []
        resolved_language: str | None = None
        total_duration = 0.0

        try:
            for payload, filename, content_type, offset in uploads:
                body = await self._post_chunk(
                    payload,
                    filename=filename,
                    content_type=content_type,
                    model=model,
                    language=language,
                    transcript_mode=transcript_mode,
                    response_format=response_format,
                    granularities=granularities,
                )
                raw_chunks.append(body)

                chunk_text = body.get("text")
                if isinstance(chunk_text, str) and chunk_text.strip():
                    texts.append(chunk_text.strip())

                if resolved_language is None:
                    candidate = body.get("language")
                    if isinstance(candidate, str) and candidate.strip():
                        resolved_language = candidate.strip()

                chunk_duration = body.get("duration")
                if isinstance(chunk_duration, (int, float)):
                    total_duration += float(chunk_duration)

                for word in body.get("words") or []:
                    if not isinstance(word, dict):
                        continue
                    shifted = dict(word)
                    for key in ("start", "end"):
                        value = shifted.get(key)
                        if isinstance(value, (int, float)):
                            shifted[key] = float(value) + offset
                    words.append(shifted)

                for segment in body.get("segments") or []:
                    if not isinstance(segment, dict):
                        continue
                    shifted = dict(segment)
                    for key in ("start", "end"):
                        value = shifted.get(key)
                        if isinstance(value, (int, float)):
                            shifted[key] = float(value) + offset
                    segments.append(shifted)
        except Exception as exc:
            logger.error("[CohereSTT] transcription failed: %s", exc, exc_info=True)
            raise RuntimeError(f"Cohere Transcribe failed: {exc}") from exc

        raw_response: dict[str, Any] = raw_chunks[0] if len(raw_chunks) == 1 else {"chunks": raw_chunks}
        if len(raw_chunks) > 1:
            raw_response["chunk_count"] = len(raw_chunks)

        return STTResult(
            text=" ".join(texts),
            language=resolved_language or (None if language == "auto" else language),
            duration=total_duration or None,
            segments=segments or None,
            words=words or None,
            raw_response=raw_response,
        )

    async def _post_chunk(
        self,
        payload: bytes,
        *,
        filename: str,
        content_type: str,
        model: str,
        language: str,
        transcript_mode: str | None,
        response_format: str,
        granularities: list[str],
    ) -> dict[str, Any]:
        """POST one audio chunk and return the decoded JSON body."""
        form: list[tuple[str, str]] = [
            ("model", model),
            ("language", language),
            ("response_format", response_format),
        ]
        if transcript_mode:
            form.append(("transcript_mode", transcript_mode))
        for granularity in granularities:
            form.append(("timestamp_granularities[]", granularity))

        logger.info(
            "[CohereSTT] transcribing model=%s language=%s mode=%s bytes=%d",
            model,
            language,
            transcript_mode or "default",
            len(payload),
        )

        response = await self.client.post(
            _TRANSCRIPTIONS_PATH,
            data=form,
            files={"file": (filename, payload, content_type)},
        )
        if response.status_code >= 400:
            detail = str(getattr(response, "text", "") or "")[:1000]
            logger.error(
                "[CohereSTT] provider rejected request status=%s detail=%s",
                response.status_code,
                detail,
            )
            response.raise_for_status()

        body = response.json()
        if not isinstance(body, dict):
            raise ValueError(f"Cohere Transcribe returned a non-object body: {type(body).__name__}")
        return body
