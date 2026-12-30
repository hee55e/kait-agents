"""DashScope Qwen realtime TTS provider implementation."""

from __future__ import annotations

import asyncio
import base64
import importlib
import logging
import math
import sys
import os
import threading
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from kait_os_main.core.tts_direct.base import BaseTTSProvider

logger = logging.getLogger(__name__)


class QwenRealtimeTTSProvider(BaseTTSProvider):
    """Alibaba Cloud DashScope Qwen realtime text-to-speech provider."""

    HTTP_URLS = {
        "singapore": "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/customization",
        "beijing": "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization",
    }
    WS_URLS = {
        "singapore": "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime",
        "beijing": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
    }
    DESIGN_MODEL = "qwen-voice-design"
    ENROLLMENT_MODEL = "qwen-voice-enrollment"
    SUPPORTED_SAMPLE_RATES = {8000, 16000, 24000, 48000}
    VALID_MODES = {"server_commit", "commit"}

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = "qwen3-tts-flash-realtime",
        default_voice: str | None = None,
        region: str = "singapore",
        response_format: str = "pcm",
        sample_rate: int = 24000,
        mode: str = "server_commit",
        base_url: str | None = None,
        websocket_url: str | None = None,
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("dashscope", api_key=api_key, api_key_env="DASHSCOPE_API_KEY")
        self.model = model
        self.default_voice = (
            default_voice
            or os.getenv("QWEN_TTS_VOICE")
            or os.getenv("QWEN3_TTS_VOICE")
            or os.getenv("DASHSCOPE_TTS_VOICE")
            or "Cherry"
        )
        self.region = (region or "singapore").strip().lower()
        self.response_format = str(response_format or "pcm").strip().lower() or "pcm"
        self.sample_rate = self._normalize_sample_rate(sample_rate)
        self.mode = self._normalize_mode(mode)
        self.base_url = base_url or self.HTTP_URLS.get(self.region, self.HTTP_URLS["singapore"])
        self.websocket_url = websocket_url or self.WS_URLS.get(self.region, self.WS_URLS["singapore"])

        if not self.api_key:
            logger.warning("DashScope API key is not configured; calls will fail")

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Synthesize text to audio chunks using the Qwen realtime SDK surface."""
        if not self.api_key:
            raise RuntimeError("DashScope API key is required for Qwen realtime synthesis")
        if not text or len(text.strip()) < 2:
            return

        dashscope_module, qwen_tts_module = self._load_sdk()
        dashscope_module.api_key = self.api_key
        dashscope_module.base_websocket_api_url = self.websocket_url

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        session_done = threading.Event()
        callback = self._build_callback(qwen_tts_module.QwenTtsRealtimeCallback, queue, loop, session_done)
        realtime_kwargs = {
            "model": kwargs.get("model") or self.model,
            "callback": callback,
            "url": kwargs.get("websocket_url") or self.websocket_url,
        }
        session_kwargs = self._build_session_kwargs(qwen_tts_module.AudioFormat, **kwargs)
        mode = str(session_kwargs.get("mode") or self.mode)
        timeout_seconds = float(kwargs.get("timeout_seconds", 60))
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        stopped = threading.Event()
        owner_lock = threading.Lock()
        owned = {"client": None, "closed": False}

        def emit(value: bytes | Exception | None) -> None:
            if not stopped.is_set() and not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, value)

        def close_owned() -> None:
            with owner_lock:
                client = owned["client"]
                if client is None or owned["closed"]:
                    return
                owned["closed"] = True
            if hasattr(client, "close"):
                client.close()

        def run_tts() -> None:
            client = None
            try:
                client = qwen_tts_module.QwenTtsRealtime(**realtime_kwargs)
                with owner_lock:
                    owned["client"] = client
                if stopped.is_set():
                    return
                client.connect()
                client.update_session(**session_kwargs)
                client.append_text(text)
                if mode == "commit":
                    if not hasattr(client, "commit"):
                        raise RuntimeError("DashScope SDK does not support commit mode for Qwen realtime TTS")
                    client.commit()
                client.finish()
                if not session_done.wait(timeout=timeout_seconds):
                    raise TimeoutError(f"Qwen realtime session did not finish within {timeout_seconds:.1f}s")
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
                # Never keep an asyncio timeout active across yield: it would
                # cancel caller work while this generator is suspended.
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
            session_done.set()
            try:
                await asyncio.wait_for(asyncio.to_thread(close_owned), timeout=5.0)
                await asyncio.wait_for(asyncio.shield(worker), timeout=5.0)
            except Exception:
                if not original_failure:
                    raise
                logger.warning("[Qwen Realtime TTS] cleanup incomplete after failure/cancellation", exc_info=True)

    def _build_session_kwargs(self, audio_format_cls: Any, **kwargs: Any) -> dict[str, Any]:
        voice_name = kwargs.get("voice_name") or kwargs.get("voice") or self.default_voice
        response_format = str(kwargs.get("response_format") or kwargs.get("format") or self.response_format).lower()
        sample_rate = self._normalize_sample_rate(kwargs.get("sample_rate", self.sample_rate))
        mode = self._normalize_mode(kwargs.get("mode", self.mode))

        session_kwargs: dict[str, Any] = {
            "voice": voice_name,
            "mode": mode,
        }

        audio_format = self._resolve_audio_format(audio_format_cls, response_format, sample_rate)
        if audio_format is not None:
            session_kwargs["response_format"] = audio_format

        passthrough_pairs = (
            ("instructions", "instructions"),
            ("optimize_instructions", "optimize_instructions"),
            ("optimizeInstructions", "optimize_instructions"),
            ("language_type", "language_type"),
            ("languageType", "language_type"),
            ("volume", "volume"),
            ("speech_rate", "speech_rate"),
            ("speechRate", "speech_rate"),
            ("pitch_rate", "pitch_rate"),
            ("pitchRate", "pitch_rate"),
            ("bit_rate", "bit_rate"),
            ("bitRate", "bit_rate"),
        )
        for source_key, target_key in passthrough_pairs:
            value = kwargs.get(source_key)
            if value is not None and target_key not in session_kwargs:
                session_kwargs[target_key] = value

        return session_kwargs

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

        logger.warning(
            "[Qwen Realtime TTS] Unsupported AudioFormat enum for response_format=%s sample_rate=%s; using SDK default",
            response_format,
            sample_rate,
        )
        return None

    def _build_callback(
        self,
        callback_base: type,
        queue: asyncio.Queue[bytes | Exception | None],
        loop: asyncio.AbstractEventLoop,
        session_done: threading.Event,
    ) -> Any:
        class _QueueCallback(callback_base):
            def on_open(self) -> None:
                logger.debug("[Qwen Realtime TTS] WebSocket opened")

            def on_close(self, close_status_code: int, close_msg: str) -> None:
                logger.debug("[Qwen Realtime TTS] WebSocket closed: code=%s msg=%s", close_status_code, close_msg)
                if not session_done.is_set():
                    self._fail(RuntimeError(f"Qwen realtime closed before session.finished: {close_status_code} {close_msg}"))

            def _fail(self, error: Exception) -> None:
                if session_done.is_set():
                    return
                if not loop.is_closed():
                    loop.call_soon_threadsafe(queue.put_nowait, error)
                session_done.set()

            def on_event(self, response: dict[str, Any]) -> None:
                if session_done.is_set():
                    return
                event_type = str(response.get("type") or "")
                if event_type == "response.audio.delta":
                    try:
                        audio_bytes = base64.b64decode(response.get("delta") or "", validate=True)
                    except Exception as exc:
                        self._fail(RuntimeError(f"Qwen realtime invalid audio delta: {exc}"))
                        return
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(queue.put_nowait, audio_bytes)
                elif event_type == "error":
                    self._fail(RuntimeError(f"Qwen realtime provider error: {response.get('error') or response}"))
                elif event_type == "session.finished":
                    session_done.set()

        return _QueueCallback()

    def _load_sdk(self) -> tuple[Any, Any]:
        try:
            dashscope_module = importlib.import_module("dashscope")
            qwen_tts_module = importlib.import_module("dashscope.audio.qwen_tts_realtime")
            return dashscope_module, qwen_tts_module
        except ImportError as exc:
            raise RuntimeError(
                "DashScope SDK is required for Qwen realtime synthesis. Install dashscope>=1.23.9."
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
    def _normalize_mode(cls, value: Any) -> str:
        mode = str(value or "server_commit").strip().lower()
        if mode not in cls.VALID_MODES:
            return "server_commit"
        return mode

    def _build_customization_payload(
        self,
        action: str,
        input_data: dict[str, Any],
        params: dict[str, Any] | None = None,
        *,
        model_name: str,
    ) -> dict[str, Any]:
        payload = {
            "model": model_name,
            "input": {
                "action": action,
                **input_data,
            },
        }
        if params:
            payload["parameters"] = params
        return payload

    async def _post(
        self,
        action: str,
        input_data: dict[str, Any],
        params: dict[str, Any] | None = None,
        *,
        model_name: str,
    ) -> dict[str, Any]:
        """Send REST requests to the DashScope customization service."""
        if not self.api_key:
            raise RuntimeError("DashScope API key is required for Qwen realtime customization")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = self._build_customization_payload(action, input_data, params, model_name=model_name)

        async with aiohttp.ClientSession() as session:
            async with session.post(self.base_url, headers=headers, json=payload, timeout=60) as response:
                result = await response.json()
                if response.status != 200:
                    logger.error("[Qwen Realtime TTS] Error %s: %s", response.status, result)
                    raise RuntimeError(f"Qwen realtime customization error {response.status}: {result}")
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
            input_data["preferred_name"] = preferred_name
        if language:
            input_data["language"] = language

        params = {
            "sample_rate": self._normalize_sample_rate(sample_rate),
            "response_format": response_format,
        }
        return await self._post("create", input_data, params, model_name=self.DESIGN_MODEL)

    async def enroll_voice(
        self,
        audio_source: str,
        *,
        target_model: str = "qwen3-tts-vc-realtime-2026-01-15",
        preferred_name: str | None = None,
    ) -> dict[str, Any]:
        """Create a cloned voice from a data URI or a public audio URL."""
        audio_source = str(audio_source or "").strip()
        if not audio_source:
            raise ValueError("audio_source is required for Qwen realtime voice cloning")

        audio_field = {"data": audio_source} if audio_source.startswith("data:") else {"url": audio_source}
        input_data: dict[str, Any] = {
            "target_model": target_model,
            "audio": audio_field,
        }
        if preferred_name:
            input_data["preferred_name"] = preferred_name
        return await self._post("create", input_data, model_name=self.ENROLLMENT_MODEL)

    async def list_voices(self, page_index: int = 0, page_size: int = 10) -> dict[str, Any]:
        """List designed voices."""
        return await self._post(
            "list",
            {"page_index": page_index, "page_size": page_size},
            model_name=self.DESIGN_MODEL,
        )

    async def query_voice(self, voice_name: str) -> dict[str, Any]:
        """Query detailed voice information by voice name."""
        return await self._post("query", {"voice": voice_name}, model_name=self.DESIGN_MODEL)

    async def delete_voice(self, voice_name: str) -> dict[str, Any]:
        """Delete a voice by voice name."""
        return await self._post("delete", {"voice": voice_name}, model_name=self.DESIGN_MODEL)
