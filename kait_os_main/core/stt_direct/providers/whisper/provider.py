"""OpenAI Whisper STT provider."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from typing import IO, Any

import aiohttp

from kait_os_main.core.stt_direct.base import BaseSTTProvider, STTResult

logger = logging.getLogger(__name__)

_LOCAL_WHISPER_MODELS: dict[str, Any] = {}


class WhisperProvider(BaseSTTProvider):
    """OpenAI Whisper STT provider supporting API and local execution."""

    def __init__(
        self,
        *,
        mode: str = "api",
        api_key: str | None = None,
        model: str = "whisper-1",
        fallback_to_api: bool = True,
    ) -> None:
        self.mode = (mode or "api").strip().lower()
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model
        self.fallback_to_api = fallback_to_api

    async def transcribe(self, audio_bytes: bytes, **kwargs: Any) -> STTResult:
        audio_format = kwargs.get("audio_format") or kwargs.get("format") or "wav"
        mode = (kwargs.get("mode") or self.mode or "api").strip().lower()
        fallback_to_api = kwargs.get("fallback_to_api", self.fallback_to_api)

        if mode not in {"api", "local", "auto"}:
            mode = "api"

        # Try local first when requested
        if mode in {"local", "auto"}:
            local_result = await self._transcribe_local(audio_bytes, audio_format=audio_format)
            if local_result and local_result.text:
                return local_result
            if mode == "local" and not fallback_to_api:
                logger.warning("Local Whisper transcription failed and fallback_to_api disabled")
                return local_result or STTResult(text="", language="unknown")
            mode = "api" if fallback_to_api else mode

        # Fallback to API when possible
        if mode == "api":
            api_result = await self._transcribe_api(audio_bytes, audio_format=audio_format)
            if api_result:
                return api_result

        logger.error("Whisper transcription failed for all configured modes")
        return STTResult(text="", language="unknown")

    async def _transcribe_api(self, audio_bytes: bytes, audio_format: str = "wav") -> STTResult | None:
        if not self.api_key:
            logger.error("OPENAI_API_KEY not set; cannot call Whisper API")
            return None

        suffix = f".{audio_format}" if audio_format and audio_format != "unknown" else ".wav"
        tmp_path: str | None = None
        file_handle: IO[bytes] | None = None

        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp_file:
                tmp_file.write(audio_bytes)
                tmp_path = tmp_file.name

            headers = {"Authorization": f"Bearer {self.api_key}"}
            form = aiohttp.FormData()
            form.add_field("model", self.model)
            form.add_field("response_format", "verbose_json")
            file_handle = open(tmp_path, "rb")
            form.add_field(
                "file",
                file_handle,
                filename=f"audio{suffix}",
                content_type=f"audio/{audio_format or 'wav'}",
            )

            async with aiohttp.ClientSession() as session:
                url = "https://api.openai.com/v1/audio/transcriptions"
                async with session.post(url, headers=headers, data=form) as response:
                    payload: dict[str, Any] = await response.json()
                    if response.status == 200:
                        return STTResult(
                            text=payload.get("text", ""),
                            language=payload.get("language", "unknown"),
                            duration=payload.get("duration"),
                            segments=payload.get("segments"),
                            confidence=payload.get("confidence"),
                            raw_response=payload,
                        )

                    logger.error("Whisper API error %s: %s", response.status, payload)
                    return STTResult(text="", language="unknown", raw_response=payload)
        except Exception as exc:  # pragma: no cover - network/runtime issues
            logger.error("Whisper API call failed: %s", exc, exc_info=True)
            return None
        finally:
            if file_handle:
                try:
                    file_handle.close()
                except OSError:
                    logger.debug("Failed to close temporary audio file handle")
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    logger.debug("Failed to remove temp file %s", tmp_path)

    async def _transcribe_local(self, audio_bytes: bytes, audio_format: str = "wav") -> STTResult | None:
        model_size = os.getenv("LOCAL_WHISPER_MODEL", "base")

        try:
            result = await asyncio.to_thread(
                _transcribe_with_local_whisper,
                audio_bytes,
                audio_format or "wav",
                model_size,
            )
        except ImportError as exc:  # pragma: no cover - optional dependency
            logger.debug("Local Whisper dependency missing: %s", exc)
            return None
        except Exception as exc:  # pragma: no cover - local runtime issues
            logger.warning("Local Whisper transcription failed: %s", exc)
            return None

        if not result:
            return None

        return STTResult(
            text=result.get("text", ""),
            language=result.get("language", "unknown"),
            raw_response=result,
        )


def _transcribe_with_local_whisper(audio_bytes: bytes, audio_format: str, model_size: str) -> dict[str, Any] | None:
    try:
        import whisper  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise exc

    model = _LOCAL_WHISPER_MODELS.get(model_size)
    if model is None:
        model = whisper.load_model(model_size)
        _LOCAL_WHISPER_MODELS[model_size] = model

    with tempfile.NamedTemporaryFile(suffix=f".{audio_format}", delete=False) as tmp_file:
        tmp_file.write(audio_bytes)
        tmp_path = tmp_file.name

    try:
        result = model.transcribe(tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            logger.debug("Failed to remove temp file %s", tmp_path)

    return result
