"""DashScope CosyVoice TTS provider implementation."""

from __future__ import annotations

import asyncio
import importlib
import logging
import math
import sys
import threading
import os
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.tts_direct.base import BaseTTSProvider

logger = logging.getLogger(__name__)


class CosyVoiceTTSProvider(BaseTTSProvider):
    """Alibaba Cloud DashScope CosyVoice text-to-speech provider."""

    HTTP_URLS = {
        "singapore": "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/customization",
        "beijing": "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization",
    }
    WS_URLS = {
        "singapore": "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
        "beijing": "wss://dashscope.aliyuncs.com/api-ws/v1/inference",
    }
    SUPPORTED_SAMPLE_RATES = {8000, 16000, 22050, 24000, 44100, 48000}
    CUSTOMIZATION_MODEL = "voice-enrollment"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = "cosyvoice-v3-flash",
        default_voice: str | None = None,
        region: str = "singapore",
        response_format: str = "mp3",
        sample_rate: int = 24000,
        base_url: str | None = None,
        websocket_url: str | None = None,
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("dashscope", api_key=api_key, api_key_env="DASHSCOPE_API_KEY")
        self.model = model
        self.default_voice = (
            default_voice
            or os.getenv("COSYVOICE_TTS_VOICE")
            or os.getenv("DASHSCOPE_TTS_VOICE")
            or "longanyang"
        )
        self.region = (region or "singapore").strip().lower()
        self.response_format = str(response_format or "mp3").strip().lower() or "mp3"
        self.sample_rate = self._normalize_sample_rate(sample_rate)
        self.base_url = base_url or self.HTTP_URLS.get(self.region, self.HTTP_URLS["singapore"])
        self.websocket_url = websocket_url or self._derive_websocket_url(base_url) or self.WS_URLS.get(
            self.region, self.WS_URLS["singapore"]
        )

        if not self.api_key:
            logger.warning("DashScope API key is not configured; calls will fail")

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Synthesize text to audio chunks using the CosyVoice SDK surface."""
        if not self.api_key:
            raise RuntimeError("DashScope API key is required for CosyVoice synthesis")
        if not text or len(text.strip()) < 2:
            return

        dashscope_module, tts_v2_module = self._load_sdk()
        dashscope_module.api_key = self.api_key
        dashscope_module.base_websocket_api_url = self.websocket_url

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        callback = self._build_callback(tts_v2_module.ResultCallback, queue, loop)
        synth_kwargs = self._build_synth_kwargs(tts_v2_module, callback=callback, **kwargs)
        timeout_seconds = float(kwargs.get("timeout_seconds", 60))
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        stopped = threading.Event()
        owner_lock = threading.Lock()
        owned = {"synthesizer": None, "closed": False}

        def emit(value: bytes | Exception | None) -> None:
            if not stopped.is_set() and not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, value)

        def close_owned() -> None:
            with owner_lock:
                synthesizer = owned["synthesizer"]
                if synthesizer is None or owned["closed"]:
                    return
                owned["closed"] = True
            close = getattr(synthesizer, "close", None)
            if callable(close):
                close()  # Public SpeechSynthesizer SDK surface.
                return
            duplex_api = getattr(synthesizer, "get_duplex_api", lambda: None)()
            if duplex_api is not None and hasattr(duplex_api, "close"):
                duplex_api.close(1000, "bye")  # Older adapter compatibility.

        def run_tts() -> None:
            synthesizer = None
            try:
                synthesizer = tts_v2_module.SpeechSynthesizer(**synth_kwargs)
                with owner_lock:
                    owned["synthesizer"] = synthesizer
                if stopped.is_set():
                    return
                if hasattr(synthesizer, "streaming_call") and hasattr(synthesizer, "streaming_complete"):
                    synthesizer.streaming_call(text)
                    synthesizer.streaming_complete()
                    # SDK wakes streaming_complete before dispatching the receiver
                    # callback. Only that callback owns success/failure publication.
                    if not callback.done.wait(timeout=timeout_seconds):
                        raise TimeoutError("CosyVoice callback completion timed out")
                else:
                    audio = synthesizer.call(text)
                    if audio:
                        emit(bytes(audio))
                    callback.completed = True
            except Exception as exc:
                emit(exc)
            finally:
                try:
                    close_owned()
                except Exception as exc:
                    emit(exc)
                emit(None)

        worker = asyncio.create_task(asyncio.to_thread(run_tts))
        deadline = loop.time() + timeout_seconds
        try:
            while True:
                # A suspended generator must never time out its caller's work.
                if queue.empty():
                    async with asyncio.timeout_at(deadline):
                        chunk = await queue.get()
                else:
                    chunk = queue.get_nowait()
                if chunk is None:
                    break
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk
        finally:
            original_failure = sys.exc_info()[0] is not None
            stopped.set()
            callback.stopped = True
            callback.done.set()  # Release callback wait on cancellation/timeout.
            try:
                await asyncio.wait_for(asyncio.to_thread(close_owned), timeout=5.0)
                await asyncio.wait_for(asyncio.shield(worker), timeout=5.0)
            except Exception:
                if not original_failure:
                    raise
                logger.warning("[CosyVoice TTS] cleanup incomplete after failure/cancellation", exc_info=True)

    def _build_synth_kwargs(self, tts_v2_module: Any, *, callback: Any, **kwargs: Any) -> dict[str, Any]:
        voice_name = kwargs.get("voice_name") or kwargs.get("voice") or self.default_voice
        model_name = kwargs.get("model") or self.model
        sample_rate = self._normalize_sample_rate(kwargs.get("sample_rate", self.sample_rate))
        response_format = str(kwargs.get("response_format") or kwargs.get("format") or self.response_format).lower()

        synth_kwargs: dict[str, Any] = {
            "model": model_name,
            "voice": voice_name,
            "callback": callback,
        }

        audio_format = self._resolve_audio_format(tts_v2_module.AudioFormat, response_format, sample_rate)
        if audio_format is not None:
            synth_kwargs["format"] = audio_format

        passthrough_pairs = (
            ("volume", "volume"),
            ("speech_rate", "speech_rate"),
            ("speechRate", "speech_rate"),
            ("pitch_rate", "pitch_rate"),
            ("pitchRate", "pitch_rate"),
            ("bit_rate", "bit_rate"),
            ("bitRate", "bit_rate"),
            ("instruction", "instruction"),
            ("word_timestamp_enabled", "word_timestamp_enabled"),
            ("enableWordTimestamp", "word_timestamp_enabled"),
        )
        for source_key, target_key in passthrough_pairs:
            value = kwargs.get(source_key)
            if value is not None and target_key not in synth_kwargs:
                synth_kwargs[target_key] = value

        return synth_kwargs

    def _resolve_audio_format(self, audio_format_cls: Any, response_format: str, sample_rate: int) -> Any | None:
        format_key = str(response_format or "").strip().lower()
        if not format_key:
            return None

        candidate_names = [
            f"{format_key.upper()}_{sample_rate}HZ_MONO_16BIT",
            f"{format_key.upper()}_{sample_rate}HZ_MONO_128KBPS",
            f"{format_key.upper()}_{sample_rate}HZ_MONO_64KBPS",
            f"{format_key.upper()}_{sample_rate}HZ_MONO_32KBPS",
        ]
        for name in candidate_names:
            value = getattr(audio_format_cls, name, None)
            if value is not None:
                return value

        if format_key != "mp3":
            logger.warning(
                "[CosyVoice TTS] Unsupported AudioFormat enum for response_format=%s sample_rate=%s; using SDK default",
                response_format,
                sample_rate,
            )
        return None

    def _build_callback(self, callback_base: type, queue: asyncio.Queue[bytes | Exception | None], loop: asyncio.AbstractEventLoop) -> Any:
        callback_done = threading.Event()

        class _QueueCallback(callback_base):
            done = callback_done
            completed = False
            failed = False
            stopped = False

            def on_open(self) -> None:
                logger.debug("[CosyVoice TTS] WebSocket opened")

            def on_complete(self) -> None:
                if self.failed or self.stopped:
                    return
                self.completed = True
                self.done.set()
                logger.debug("[CosyVoice TTS] Synthesis complete")

            def on_error(self, message: str) -> None:
                if self.failed or self.completed or self.stopped:
                    return
                self.failed = True
                if not loop.is_closed():
                    loop.call_soon_threadsafe(queue.put_nowait, RuntimeError(f"CosyVoice provider error: {message}"))
                self.done.set()  # Error is queued before the worker can emit None.

            def on_close(self) -> None:
                if not self.completed and not self.failed and not self.stopped:
                    self.on_error("closed before completion")

            def on_event(self, message: Any) -> None:
                logger.debug("[CosyVoice TTS] Event: %s", message)

            def on_data(self, data: bytes) -> None:
                if not self.failed and not self.stopped and not loop.is_closed():
                    loop.call_soon_threadsafe(queue.put_nowait, bytes(data))

        return _QueueCallback()

    def _load_sdk(self) -> tuple[Any, Any]:
        try:
            dashscope_module = importlib.import_module("dashscope")
            tts_v2_module = importlib.import_module("dashscope.audio.tts_v2")
            return dashscope_module, tts_v2_module
        except ImportError as exc:
            raise RuntimeError(
                "DashScope SDK is required for CosyVoice synthesis. Install dashscope>=1.25.8."
            ) from exc

    @classmethod
    def _normalize_sample_rate(cls, value: Any) -> int:
        try:
            sample_rate = int(value)
        except (TypeError, ValueError):
            return 24000
        if sample_rate not in cls.SUPPORTED_SAMPLE_RATES:
            return 24000
        return sample_rate

    @classmethod
    def _derive_websocket_url(cls, base_url: str | None) -> str | None:
        if not base_url:
            return None
        normalized = str(base_url).strip().rstrip("/")
        if not normalized.startswith("http"):
            return None
        if normalized.endswith("/api/v1"):
            return normalized.replace("https://", "wss://").replace("http://", "ws://").replace(
                "/api/v1", "/api-ws/v1/inference"
            )
        return None

    def _build_customization_payload(
        self,
        action: str,
        input_data: dict[str, Any],
        params: dict[str, Any] | None = None,
        model_name: str = CUSTOMIZATION_MODEL,
    ) -> dict[str, Any]:
        payload = {
            "model": model_name,
            "input": {
                "action": action,
                **input_data,
            },
            "parameters": params or {},
        }
        return payload

    async def _post(
        self,
        action: str,
        input_data: dict[str, Any],
        params: dict[str, Any] | None = None,
        model_name: str = CUSTOMIZATION_MODEL,
    ) -> dict[str, Any]:
        """Send REST requests to the DashScope customization service."""
        if not self.api_key:
            raise RuntimeError("DashScope API key is required for CosyVoice customization")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = self._build_customization_payload(action, input_data, params, model_name=model_name)

        async with aiohttp.ClientSession() as session:
            async with session.post(self.base_url, headers=headers, json=payload, timeout=60) as response:
                result = await response.json()
                if response.status != 200:
                    logger.error("[CosyVoice] Error %s: %s", response.status, result)
                    raise RuntimeError(f"CosyVoice API error {response.status}: {result}")
                return result

    async def create_voice(
        self,
        voice_prompt: str,
        preview_text: str,
        preferred_name: str | None = None,
        *,
        target_model: str | None = None,
        language: str | None = None,
        sample_rate: int = 24000,
        response_format: str = "wav",
    ) -> dict[str, Any]:
        """Create a designed voice from a text description."""
        input_data: dict[str, Any] = {
            "target_model": target_model or self.model,
            "voice_prompt": voice_prompt,
            "preview_text": preview_text,
        }
        if preferred_name:
            input_data["prefix"] = preferred_name
        if language:
            input_data["language"] = language

        params = {
            "sample_rate": self._normalize_sample_rate(sample_rate),
            "response_format": response_format,
        }
        return await self._post("create_voice", input_data, params)

    async def enroll_voice(
        self,
        audio_url: str,
        *,
        target_model: str = "cosyvoice-v3.5-plus",
        prefix: str = "voice",
        language_hints: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a cloned voice from a public audio URL."""
        input_data: dict[str, Any] = {
            "target_model": target_model,
            "prefix": prefix,
            "url": audio_url,
        }
        if language_hints:
            input_data["language_hints"] = language_hints
        return await self._post("create_voice", input_data)

    async def list_voices(self, page_index: int = 0, page_size: int = 10) -> dict[str, Any]:
        """List created voices."""
        return await self._post("list_voice", {"page_index": page_index, "page_size": page_size})

    async def query_voice(self, voice_name: str) -> dict[str, Any]:
        """Query detailed voice information by voice_id."""
        return await self._post("query_voice", {"voice_id": voice_name})

    async def delete_voice(self, voice_name: str) -> dict[str, Any]:
        """Delete a voice by voice_id."""
        return await self._post("delete_voice", {"voice_id": voice_name})
