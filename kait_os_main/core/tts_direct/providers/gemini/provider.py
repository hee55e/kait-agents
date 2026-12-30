"""Gemini TTS provider implementation."""

from __future__ import annotations

import base64
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.tts_direct.base import BaseTTSProvider

logger = logging.getLogger(__name__)


class GeminiTTSProvider(BaseTTSProvider):
    """Gemini text-to-speech provider using the REST API."""

    API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = "gemini-2.5-flash-preview-tts",
        default_voice: str | None = None,
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("google", api_key=api_key, api_key_env="GOOGLE_API_KEY")
        self.model = model
        self.default_voice = default_voice or os.getenv("GEMINI_TTS_VOICE", "Kore")
        if not self.api_key:
            logger.warning("Gemini API key is not configured; calls will fail")

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        if self.api_key is None:
            raise RuntimeError("Gemini API key is required for TTS synthesis")

        # Filter empty or very short text
        if not text or len(text.strip()) < 2:
            logger.warning(f"Gemini TTS: Skipping empty or too short text: '{text}'")
            return

        voice_name = kwargs.get("voice_name") or kwargs.get("voiceName") or self.default_voice
        sample_rate = int(kwargs.get("sample_rate", 24000))
        channels = int(kwargs.get("channels", 1))
        bits_per_sample = int(kwargs.get("bits_per_sample", 16))
        chunk_size = int(kwargs.get("chunk_size", 16 * 1024))
        if (sample_rate, channels, bits_per_sample) != (24000, 1, 16):
            raise ValueError("Gemini TTS returns 24000Hz mono PCM16; resample/encode outside this provider")

        if not voice_name:
            raise RuntimeError("voice_name must be provided for Gemini TTS")

        contents = kwargs.get("contents") or [{"parts": [{"text": text or ""}]}]
        if "generation_config" in kwargs and kwargs["generation_config"] is not None:
            generation_config = dict(kwargs["generation_config"])
        else:
            generation_config = {"responseModalities": ["AUDIO"]}
        generation_config.setdefault("responseModalities", generation_config.get("response_modalities") or ["AUDIO"])

        if "speech_config" in kwargs and kwargs["speech_config"] is not None:
            speech_config = dict(kwargs["speech_config"])
        else:
            speech_config = {}

        voice_config = speech_config.setdefault("voiceConfig", {})
        prebuilt_config = voice_config.setdefault("prebuiltVoiceConfig", {})
        prebuilt_config.setdefault("voiceName", voice_name)

        # speechConfig must be nested inside generationConfig
        generation_config["speechConfig"] = speech_config

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config,
        }

        url = f"{self.API_BASE}/{self.model}:generateContent"

        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                params={"key": self.api_key},
                json=payload,
                headers={"Content-Type": "application/json"},
            ) as response:
                data = await response.json()

                if response.status != 200:
                    logger.error("Gemini TTS error %s: %s", response.status, data)
                    raise RuntimeError(f"Gemini TTS API error {response.status}: {data}")

        inline_data = self._extract_inline_audio(data)
        audio_data = base64.b64decode(inline_data, validate=True)
        wav_bytes = self._pcm_to_wav(audio_data, sample_rate, channels, bits_per_sample)

        for index in range(0, len(wav_bytes), chunk_size):
            yield wav_bytes[index : index + chunk_size]

    def _extract_inline_audio(self, response_payload: dict[str, Any]) -> str:
        try:
            candidates = response_payload.get("candidates", [])
            if not candidates:
                raise KeyError("No candidates in response")

            candidate = candidates[0]

            # Check finish reason
            finish_reason = candidate.get("finishReason", "UNKNOWN")
            if finish_reason != "STOP":
                logger.warning(f"Gemini TTS finished with reason: {finish_reason}")
                # If finishReason is not STOP, there might be no content
                if "content" not in candidate:
                    raise KeyError(f"No content in response (finishReason={finish_reason})")

            parts = candidate["content"]["parts"]
            inline = next(
                (
                    part.get("inlineData") or part.get("inline_data")
                    for part in parts
                    if "inlineData" in part or "inline_data" in part
                ),
                None,
            )
            if not inline or "data" not in inline:
                raise KeyError("inlineData.data missing")
            return inline["data"]
        except (KeyError, IndexError) as exc:
            logger.error("Malformed Gemini TTS response: %s", response_payload)
            raise RuntimeError("Gemini TTS response missing inline audio data") from exc

    def _pcm_to_wav(
        self,
        pcm_data: bytes,
        sample_rate: int,
        channels: int,
        bits_per_sample: int,
    ) -> bytes:
        byte_rate = sample_rate * channels * bits_per_sample // 8
        block_align = channels * bits_per_sample // 8
        data_size = len(pcm_data)
        chunk_size = 36 + data_size

        header = bytearray()
        header.extend(b"RIFF")
        header.extend(chunk_size.to_bytes(4, "little"))
        header.extend(b"WAVE")
        header.extend(b"fmt ")
        header.extend((16).to_bytes(4, "little"))
        header.extend((1).to_bytes(2, "little"))
        header.extend(channels.to_bytes(2, "little"))
        header.extend(sample_rate.to_bytes(4, "little"))
        header.extend(byte_rate.to_bytes(4, "little"))
        header.extend(block_align.to_bytes(2, "little"))
        header.extend(bits_per_sample.to_bytes(2, "little"))
        header.extend(b"data")
        header.extend(data_size.to_bytes(4, "little"))

        return bytes(header) + pcm_data
