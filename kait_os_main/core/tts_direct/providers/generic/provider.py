"""Generic TTS provider for OpenAI-compatible APIs (including Groq and OpenAI)."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.tts_direct.base import BaseTTSProvider

logger = logging.getLogger(__name__)


class GenericTTSProvider(BaseTTSProvider):
    """
    Generic TTS provider for OpenAI-compatible speech APIs.

    Uses the OpenAI speech dialect with explicitly configured compatible endpoints.
    Retired Groq PlayAI settings fail visibly; Orpheus is not automatically admitted.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "gpt-4o-mini-tts",
        voice: str = "marin",
        response_format: str = "mp3",
        speed: float = 1.0,
        instructions: str | None = None,
        language: str | None = None,
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("openai", api_key=api_key, api_key_env="OPENAI_API_KEY")
        self.base_url = base_url or "https://api.openai.com/v1"
        self.model = model
        self.voice = voice
        self.response_format = response_format
        self.speed = speed
        self.instructions = instructions
        self.language = language
        self._client = None

    @property
    def client(self):
        """Lazy-init HTTP client."""
        if self._client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError:
                raise ImportError("openai package required for GenericTTSProvider. Install with: pip install openai")

            self._client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
            )
        return self._client

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Stream synthesized audio chunks."""
        request_kwargs = self._build_request_kwargs(text, **kwargs)

        try:
            async with self.client.audio.speech.with_streaming_response.create(**request_kwargs) as response:
                async for chunk in response.iter_bytes():
                    if chunk:
                        yield chunk

        except Exception as exc:
            logger.error(
                "GenericTTS synthesis failed (model=%s, base_url=%s): %s",
                request_kwargs.get("model", self.model),
                self.base_url,
                exc,
                exc_info=True,
            )
            raise

    @staticmethod
    def _coerce_optional_string(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    def _resolve_voice_value(self, **kwargs: Any) -> str | dict[str, str]:
        raw_voice = kwargs.get("voice")
        if raw_voice is None:
            raw_voice = kwargs.get("voice_name")
        if raw_voice is None and kwargs.get("voice_id") is not None:
            raw_voice = {"id": kwargs.get("voice_id")}
        if raw_voice is None:
            raw_voice = self.voice

        if isinstance(raw_voice, dict):
            voice_id = self._coerce_optional_string(raw_voice.get("id"))
            if voice_id:
                return {"id": voice_id}
            return {str(key): str(value) for key, value in raw_voice.items() if value is not None}

        if isinstance(raw_voice, str):
            normalized = raw_voice.strip()
            if normalized.startswith("voice_"):
                return {"id": normalized}
            return normalized

        return str(raw_voice)

    def _build_request_kwargs(self, text: str, **kwargs: Any) -> dict[str, Any]:
        model = kwargs.get("model", self.model)
        endpoint = urlsplit(self.base_url)
        if (endpoint.scheme == "https" and endpoint.hostname == "api.groq.com"
                and endpoint.port in {None, 443} and endpoint.path.rstrip("/") == "/openai/v1"
                and model in {"playai-tts", "playai-tts-arabic"}):
            raise ValueError("Groq PlayAI TTS retired on 2025-12-31; select a supported model, voice and format explicitly. No automatic Orpheus substitution.")
        response_format = kwargs.get("response_format")
        if response_format is None:
            response_format = kwargs.get("format")

        request_kwargs: dict[str, Any] = {
            "model": kwargs.get("model", self.model),
            "voice": self._resolve_voice_value(**kwargs),
            "input": text,
            "response_format": response_format or self.response_format,
            "speed": kwargs.get("speed", self.speed),
        }

        instructions = self._coerce_optional_string(kwargs.get("instructions"))
        if instructions is None:
            instructions = self._coerce_optional_string(self.instructions)
        if instructions is not None:
            request_kwargs["instructions"] = instructions

        # Keep language accepted at the caller boundary for compatibility, but
        # speech.create has no language field; do not smuggle it via extra_body.

        return request_kwargs
