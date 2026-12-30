"""Gemini Lyria realtime music generation provider."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import (
    BaseMusicGenerationProvider,
    BaseMusicGenerationSession,
    MusicGenerationAudioChunk,
    MusicGenerationConfig,
    MusicGenerationEvent,
    WeightedPrompt,
    coerce_music_generation_config,
    coerce_weighted_prompts,
    decode_audio_chunk_data,
)

logger = logging.getLogger(__name__)


class GeminiLyriaRealtimeSession(BaseMusicGenerationSession):
    """Thin wrapper around google-genai live music sessions."""

    def __init__(
        self,
        *,
        sdk_session: Any,
        session_manager: Any,
        model: str,
        sample_rate_hz: int = 48000,
        channels: int = 2,
        bit_depth: int = 16,
    ) -> None:
        self._sdk_session = sdk_session
        self._session_manager = session_manager
        self.model = model
        self.sample_rate_hz = sample_rate_hz
        self.channels = channels
        self.bit_depth = bit_depth
        self._closed = False

    async def set_weighted_prompts(self, prompts: list[WeightedPrompt | dict[str, Any]]) -> None:
        normalized = [
            prompt.model_dump(exclude_none=True)
            for prompt in coerce_weighted_prompts(prompts)
        ]
        await self._sdk_session.set_weighted_prompts(prompts=normalized)

    async def set_music_generation_config(self, config: MusicGenerationConfig | dict[str, Any]) -> None:
        normalized = coerce_music_generation_config(config)
        if normalized.audio_format not in {None, "pcm16"} or normalized.sample_rate_hz not in {None, 48000}:
            raise ValueError("Lyria emits pcm16 stereo at 48000Hz; resample/encode outside this provider")
        await self._sdk_session.set_music_generation_config(
            config=normalized.model_dump(exclude_none=True, exclude={"audio_format", "sample_rate_hz"})
        )

    async def play(self) -> None:
        await self._sdk_session.play()

    async def pause(self) -> None:
        await self._sdk_session.pause()

    async def stop(self) -> None:
        await self._sdk_session.stop()

    async def reset_context(self) -> None:
        await self._sdk_session.reset_context()

    async def receive(self) -> AsyncIterator[MusicGenerationEvent]:
        async for message in self._sdk_session.receive():
            yield self._normalize_message(message)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._session_manager is not None and hasattr(self._session_manager, "__aexit__"):
            await self._session_manager.__aexit__(None, None, None)
            return
        close_fn = getattr(self._sdk_session, "close", None)
        if callable(close_fn):
            maybe_coro = close_fn()
            if hasattr(maybe_coro, "__await__"):
                await maybe_coro

    def _normalize_message(self, message: Any) -> MusicGenerationEvent:
        server_content = getattr(message, "server_content", None) or getattr(message, "serverContent", None)
        raw_chunks = []
        filtered_prompt = None

        if server_content is not None:
            raw_chunks = (
                getattr(server_content, "audio_chunks", None)
                or getattr(server_content, "audioChunks", None)
                or []
            )
            filtered_prompt = (
                getattr(server_content, "filtered_prompt", None)
                or getattr(server_content, "filteredPrompt", None)
            )

        audio_chunks = []
        for chunk in raw_chunks:
            data = decode_audio_chunk_data(getattr(chunk, "data", None))
            if not data:
                continue
            audio_chunks.append(
                MusicGenerationAudioChunk(
                    data=data,
                    sample_rate_hz=self.sample_rate_hz,
                    channels=self.channels,
                    bit_depth=self.bit_depth,
                )
            )

        return MusicGenerationEvent(
            audio_chunks=audio_chunks,
            filtered_prompt=filtered_prompt,
            raw_message=message,
        )


class GeminiLyriaRealtimeProvider(BaseMusicGenerationProvider):
    """Realtime music provider for Gemini Lyria."""

    DEFAULT_MODEL = "models/lyria-realtime-exp"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        api_version: str = "v1alpha",
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("google", api_key=api_key, api_key_env="GOOGLE_API_KEY")
        self.model = model
        self.api_version = api_version
        self._client = None

    def _get_client(self):
        if self._client is None:
            if not self.api_key:
                raise RuntimeError("Gemini API key is required for Lyria realtime music generation")
            try:
                from google import genai
            except ImportError as exc:
                raise ImportError("google-genai package required. Install with: pip install google-genai") from exc
            self._client = genai.Client(
                api_key=self.api_key,
                http_options={
                    "api_version": self.api_version,
                    "async_client_args": {"transport": httpx.AsyncHTTPTransport()},
                },
            )
        return self._client

    async def connect(self, **kwargs: Any) -> BaseMusicGenerationSession:
        client = self._get_client()
        model = kwargs.get("model") or self.model
        autoplay = bool(kwargs.get("autoplay", False))

        session_manager = client.aio.live.music.connect(model=model)
        sdk_session = await session_manager.__aenter__()
        session = GeminiLyriaRealtimeSession(
            sdk_session=sdk_session,
            session_manager=session_manager,
            model=model,
        )

        try:
            prompts = kwargs.get("weighted_prompts") or kwargs.get("prompts")
            if prompts:
                await session.set_weighted_prompts(prompts)

            config = kwargs.get("music_generation_config") or kwargs.get("config")
            if config:
                await session.set_music_generation_config(config)

            if autoplay:
                await session.play()
        except BaseException:
            try:
                await asyncio.wait_for(session.close(), timeout=5.0)
            except BaseException:
                logger.warning("Lyria setup cleanup failed", exc_info=True)
            raise
        return session
