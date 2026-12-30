"""ElevenLabs STT provider (Scribe v2 batch multipart only)."""

from __future__ import annotations

import logging
import os
from typing import Any

from kait_os_main.core.stt_direct.base import BaseSTTProvider, STTResult

logger = logging.getLogger(__name__)


class ElevenLabsSTTProvider(BaseSTTProvider):
    """Scribe v2 batch multipart STT; realtime WebSocket STT is not implemented.

    Constructor model normalization is lazy. A per-call batch model can override
    a configured realtime model before transcription validates the transport.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = "scribe_v2",
        language_code: str | None = None,
        speaker_diarization: bool = False,
        num_speakers: int | None = None,
        audio_events: bool = False,
    ) -> None:
        """
        Initialize ElevenLabs STT provider.

        Args:
            api_key: ElevenLabs API key (or ELEVENLABS_API_KEY env var)
            model: "scribe_v2" for batch transcription
            language_code: Optional language code (e.g., "en", "ko", "ja")
            speaker_diarization: Enable speaker identification
            num_speakers: Number of speakers (1-32, default auto-detect)
            audio_events: Strict bool; include non-speech sounds (default False).
        """
        self._client = None
        if not isinstance(audio_events, bool):
            raise TypeError("audio_events must be a bool")
        self.api_key = api_key or os.getenv("ELEVENLABS_API_KEY")
        self.model = self._normalize_model_id(model)
        self.language_code = language_code
        self.speaker_diarization = speaker_diarization
        self.num_speakers = num_speakers
        self.audio_events = audio_events

    @staticmethod
    def _normalize_model_id(model: str | None) -> str:
        normalized = str(model or "").strip().lower().replace("-", "_")
        if not normalized:
            return "scribe_v2"
        if normalized == "scribe_v1":
            logger.warning(
                "[ElevenLabsSTT] Mapping legacy model alias scribe_v1 to scribe_v2"
            )
            return "scribe_v2"
        return normalized

    @property
    def client(self):
        """Lazy-init HTTP client."""
        if self._client is None:
            try:
                import httpx
            except ImportError:
                raise ImportError("httpx package required for ElevenLabsSTTProvider. Install with: pip install httpx")

            self._client = httpx.AsyncClient(
                base_url="https://api.elevenlabs.io/v1",
                headers={
                    "xi-api-key": self.api_key,
                },
                timeout=300.0,  # 5 minutes for large files
            )
        return self._client

    async def transcribe(self, audio_bytes: bytes, **kwargs: Any) -> STTResult:
        """
        Transcribe audio using ElevenLabs Scribe API.

        Docs: https://elevenlabs.io/docs/api-reference/speech-to-text
        """
        audio_format = kwargs.get("audio_format", "webm")
        model = self._normalize_model_id(kwargs.get("model", self.model))
        if model == "scribe_v2_realtime":
            raise ValueError("scribe_v2_realtime requires WebSocket STT; batch transcribe does not implement it")
        audio_events = kwargs.get("audio_events", self.audio_events)
        if not isinstance(audio_events, bool):
            raise TypeError("audio_events must be a bool")
        language_code = kwargs.get("language_code", self.language_code)

        # Determine content type
        content_type_map = {
            "webm": "audio/webm",
            "wav": "audio/wav",
            "mp3": "audio/mpeg",
            "mp4": "audio/mp4",
            "ogg": "audio/ogg",
            "flac": "audio/flac",
        }
        content_type = content_type_map.get(audio_format, "audio/webm")

        suffix = f".{audio_format}" if audio_format else ".webm"

        try:
            files = {"file": (f"audio{suffix}", audio_bytes, content_type)}
            data = {"model_id": model}
            if language_code:
                data["language_code"] = language_code
            if self.speaker_diarization:
                data["diarize"] = "true"
            if self.num_speakers:
                data["num_speakers"] = str(self.num_speakers)
            data["tag_audio_events"] = "true" if audio_events else "false"

            logger.info("[ElevenLabsSTT] Transcribing with model_id=%s", model)

            response = await self.client.post(
                "/speech-to-text",
                files=files,
                data=data,
            )
            try:
                response.raise_for_status()
            except Exception as exc:
                response_detail = str(getattr(response, "text", "") or "")[:1000]
                logger.error(
                    "[ElevenLabsSTT] Provider rejected request status=%s detail=%s",
                    getattr(response, "status_code", "unknown"),
                    response_detail,
                )
                raise exc
            result = response.json()

            # Parse response
            text = result.get("text", "")
            language = result.get("language_code")

            # Extract segments if available (word-level timestamps)
            segments = None
            words = result.get("words")
            if words:
                segments = [
                    {
                        "text": w.get("text", ""),
                        "start": w.get("start"),
                        "end": w.get("end"),
                        "type": w.get("type", "word"),
                        "speaker_id": w.get("speaker_id"),
                    }
                    for w in words
                ]

            return STTResult(
                text=text,
                language=language,
                confidence=result.get("language_probability"),
                segments=segments,
                raw_response=result,
            )

        except Exception as e:
            logger.error("[ElevenLabsSTT] Transcription failed: %s", e, exc_info=True)
            raise RuntimeError(f"ElevenLabs STT transcription failed: {e}") from e

    async def close(self):
        """Close HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self):
        """Async context manager entry - [PERF] 안전한 리소스 관리"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - [PERF] 클라이언트 정리 보장"""
        await self.close()
        return False

    def __del__(self):
        """
        Cleanup on deletion - [PERF] 동기 정리 시도
        주의: __del__은 비동기 정리에 신뢰할 수 없음. async with 사용 권장.
        """
        if self._client is not None:
            try:
                # httpx.AsyncClient는 동기적 __del__을 가짐
                # 하지만 명시적으로 닫지 않으면 경고 발생
                import warnings

                warnings.warn(
                    f"Unclosed {self.__class__.__name__}. Use 'async with' or call 'await close()'.",
                    ResourceWarning,
                    stacklevel=2,
                )
            except Exception:
                pass
