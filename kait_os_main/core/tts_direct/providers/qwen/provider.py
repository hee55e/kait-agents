"""DashScope Qwen TTS provider implementation."""

from __future__ import annotations

import base64
import codecs
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.tts_direct.base import BaseTTSProvider
from kait_os_main.utils.logger import summarize_http_error_metadata

logger = logging.getLogger(__name__)


class QwenTTSProvider(BaseTTSProvider):
    """Alibaba Cloud DashScope Qwen speech synthesis provider."""

    HTTP_ROOTS = {
        "singapore": "https://dashscope-intl.aliyuncs.com/api/v1",
        "beijing": "https://dashscope.aliyuncs.com/api/v1",
    }
    GENERATION_PATH = "/services/aigc/multimodal-generation/generation"
    HTTP_URLS = {
        "singapore": "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/customization",
        "beijing": "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization",
    }
    DESIGN_MODEL = "qwen-voice-design"
    ENROLLMENT_MODEL = "qwen-voice-enrollment"
    SUPPORTED_SAMPLE_RATES = {8000, 16000, 24000, 48000}
    SUPPORTED_LANGUAGE_TYPES = {
        "Auto",
        "Chinese",
        "English",
        "German",
        "Italian",
        "Portuguese",
        "Spanish",
        "Japanese",
        "Korean",
        "French",
        "Russian",
    }

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = "qwen3-tts-flash",
        default_voice: str | None = None,
        language_type: str = "Auto",
        region: str = "singapore",
        base_url: str | None = None,
        generation_url: str | None = None,
        stream_output: bool = True,
        chunk_size: int = 16 * 1024,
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
        self.language_type = self._normalize_language_type(language_type)
        self.region = (region or "singapore").strip().lower()
        self.base_url = base_url or self.HTTP_URLS.get(self.region, self.HTTP_URLS["singapore"])
        self.generation_url = generation_url or self._build_generation_url(self.region)
        self.stream_output = bool(stream_output)
        self.chunk_size = max(1024, int(chunk_size))

        if not self.api_key:
            logger.warning("DashScope API key is not configured; calls will fail")

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Synthesize text using the Qwen TTS HTTP API."""
        if not self.api_key:
            raise RuntimeError("DashScope API key is required for Qwen TTS synthesis")
        if not text or len(text.strip()) < 2:
            return

        stream_output = bool(kwargs.get("stream_output", kwargs.get("stream", self.stream_output)))
        payload = self._build_generation_payload(text, **kwargs)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if stream_output:
            headers["X-DashScope-SSE"] = "enable"

        timeout = aiohttp.ClientTimeout(total=float(kwargs.get("timeout_seconds", 120)))
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(self.generation_url, headers=headers, json=payload) as response:
                if response.status != 200:
                    error_text = await response.text()
                    try:
                        error_payload = json.loads(error_text)
                    except (TypeError, json.JSONDecodeError):
                        error_payload = None
                    error_summary = summarize_http_error_metadata(
                        status_code=response.status,
                        content_type=response.headers.get("content-type"),
                        content_length=len(error_text.encode("utf-8")),
                        payload=error_payload,
                    )
                    logger.error("[Qwen TTS] API error: %s", error_summary)
                    raise RuntimeError(f"Qwen TTS API error: {error_summary}")

                if stream_output:
                    async for chunk in self._iter_sse_audio_chunks(response):
                        if chunk:
                            yield chunk
                    return

                result = await response.json()
                audio_url = self._extract_audio_url(result)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(audio_url) as audio_response:
                if audio_response.status != 200:
                    error_text = await audio_response.text()
                    try:
                        error_payload = json.loads(error_text)
                    except (TypeError, json.JSONDecodeError):
                        error_payload = None
                    error_summary = summarize_http_error_metadata(
                        status_code=audio_response.status,
                        content_type=audio_response.headers.get("content-type"),
                        content_length=len(error_text.encode("utf-8")),
                        payload=error_payload,
                    )
                    logger.error("[Qwen TTS] Audio download error: %s", error_summary)
                    raise RuntimeError(f"Qwen TTS audio download error: {error_summary}")

                async for chunk in audio_response.content.iter_chunked(int(kwargs.get("chunk_size", self.chunk_size))):
                    if chunk:
                        yield bytes(chunk)

    def _build_generation_payload(self, text: str, **kwargs: Any) -> dict[str, Any]:
        voice_name = kwargs.get("voice_name") or kwargs.get("voice") or self.default_voice
        language_type = self._normalize_language_type(kwargs.get("language_type", self.language_type))

        payload: dict[str, Any] = {
            "model": kwargs.get("model") or self.model,
            "input": {
                "text": text,
                "voice": voice_name,
            },
        }
        if language_type and language_type != "Auto":
            payload["input"]["language_type"] = language_type

        parameters: dict[str, Any] = {}
        instructions = self._coerce_optional_string(kwargs.get("instructions"))
        if instructions is not None:
            parameters["instructions"] = instructions
        optimize_instructions = kwargs.get("optimize_instructions")
        if optimize_instructions is None:
            optimize_instructions = kwargs.get("optimizeInstructions")
        if optimize_instructions is not None:
            parameters["optimize_instructions"] = bool(optimize_instructions)
        if parameters:
            payload["parameters"] = parameters

        return payload

    async def _iter_sse_audio_chunks(self, response: aiohttp.ClientResponse) -> AsyncIterator[bytes]:
        buffer = ""
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        async for raw_chunk in response.content.iter_chunked(self.chunk_size):
            if not raw_chunk:
                continue
            buffer += decoder.decode(raw_chunk, final=False)
            buffer = buffer.replace("\r\n", "\n")

            while "\n\n" in buffer:
                event_text, buffer = buffer.split("\n\n", 1)
                payload = self._parse_sse_event(event_text)
                if payload is None:
                    continue
                data = self._decode_sse_audio(payload)
                if data:
                    yield data

        buffer += decoder.decode(b"", final=True)
        buffer = buffer.replace("\r\n", "\n")
        trailing_payload = self._parse_sse_event(buffer)
        if trailing_payload is not None:
            data = self._decode_sse_audio(trailing_payload)
            if data:
                yield data

    @staticmethod
    def _decode_sse_audio(payload: dict[str, Any]) -> bytes:
        try:
            data = payload.get("output", {}).get("audio", {}).get("data")
            return base64.b64decode(data, validate=True) if data else b""
        except Exception as exc:
            raise RuntimeError("Qwen TTS invalid SSE audio payload") from exc

    def _parse_sse_event(self, event_text: str) -> dict[str, Any] | None:
        if not event_text.strip():
            return None

        data_lines: list[str] = []
        event_type: str | None = None
        for raw_line in event_text.split("\n"):
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_type = line[6:].strip()
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].strip())

        if event_type in {"done", "end", "close", "complete"} and not data_lines:
            return None
        if not data_lines:
            return None

        data_str = "\n".join(data_lines).strip()
        if data_str == "[DONE]":
            return None

        try:
            payload = json.loads(data_str)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Qwen TTS invalid SSE JSON payload") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Qwen TTS SSE payload must be an object")
        if event_type == "error" or payload.get("code") or payload.get("error"):
            raise RuntimeError(f"Qwen TTS provider error: {payload.get('code') or 'error'}")
        return payload

    def _extract_audio_url(self, payload: dict[str, Any]) -> str:
        try:
            audio_url = str(payload["output"]["audio"]["url"]).strip()
        except Exception as exc:
            logger.error("Malformed Qwen TTS response: %s", payload)
            raise RuntimeError("Qwen TTS response missing output.audio.url") from exc
        if not audio_url:
            raise RuntimeError("Qwen TTS response returned an empty audio URL")
        return audio_url

    def _build_generation_url(self, region: str) -> str:
        root = self.HTTP_ROOTS.get(region, self.HTTP_ROOTS["singapore"]).rstrip("/")
        return f"{root}{self.GENERATION_PATH}"

    @classmethod
    def _normalize_language_type(cls, value: Any) -> str:
        normalized = str(value or "Auto").strip()
        if not normalized:
            return "Auto"
        for supported in cls.SUPPORTED_LANGUAGE_TYPES:
            if normalized.casefold() == supported.casefold():
                return supported
        return "Auto"

    @staticmethod
    def _coerce_optional_string(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    @classmethod
    def _normalize_sample_rate(cls, value: Any) -> int:
        try:
            sample_rate = int(value)
        except (TypeError, ValueError):
            return 24000
        if sample_rate not in cls.SUPPORTED_SAMPLE_RATES:
            return 24000
        return sample_rate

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
            raise RuntimeError("DashScope API key is required for Qwen TTS customization")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = self._build_customization_payload(action, input_data, params, model_name=model_name)

        async with aiohttp.ClientSession() as session:
            async with session.post(self.base_url, headers=headers, json=payload, timeout=60) as response:
                result = await response.json()
                if response.status != 200:
                    logger.error("[Qwen TTS] Error %s: %s", response.status, result)
                    raise RuntimeError(f"Qwen TTS customization error {response.status}: {result}")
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
        target_model: str = "qwen3-tts-vc-2026-01-22",
        preferred_name: str | None = None,
    ) -> dict[str, Any]:
        """Create a cloned voice from a data URI or a public audio URL."""
        audio_source = str(audio_source or "").strip()
        if not audio_source:
            raise ValueError("audio_source is required for Qwen voice cloning")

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
