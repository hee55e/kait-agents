"""ElevenLabs TTS provider implementation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp
from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.tts_direct.base import BaseTTSProvider

logger = logging.getLogger(__name__)

_VOICE_ID_EXACT_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_PUBLIC_USER_ID_EXACT_PATTERN = re.compile(r"^[a-f0-9]{64}$")

_MISSING_PERMISSION_PATTERN = re.compile(
    r"missing the permission\s+([A-Za-z0-9_:-]+)",
    re.IGNORECASE,
)


class ElevenLabsAPIError(RuntimeError):
    """Structured ElevenLabs HTTP failure without exposing credential material."""

    def __init__(self, *, status: int, response_text: str) -> None:
        self.status = int(status)
        self.response_text = str(response_text or "")
        try:
            parsed = json.loads(self.response_text)
        except (TypeError, ValueError):
            parsed = {}
        self.payload = parsed if isinstance(parsed, dict) else {}
        detail = self.payload.get("detail")
        self.detail = dict(detail) if isinstance(detail, dict) else {}
        self.provider_code = str(self.detail.get("code") or "").strip() or None
        self.provider_status = str(self.detail.get("status") or "").strip() or None
        provider_message = str(self.detail.get("message") or "").strip()
        permission_match = _MISSING_PERMISSION_PATTERN.search(provider_message)
        self.missing_permission = permission_match.group(1) if permission_match else None
        super().__init__(f"ElevenLabs API error {self.status}: {self.response_text}")

    def is_missing_permission(self, permission: str) -> bool:
        return (
            self.status in {401, 403}
            and (
                self.provider_code in {"unauthorized", "forbidden", "missing_permissions"}
                or self.provider_status == "missing_permissions"
            )
            and (self.missing_permission or "").lower() == permission.lower()
        )


def _looks_like_url(raw: Any) -> bool:
    value = str(raw or "").strip()
    if not value:
        return False
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    return bool(parsed.scheme and parsed.netloc)


def _is_voice_id_candidate(value: str) -> bool:
    token = str(value or "").strip()
    if not token:
        return False
    if _PUBLIC_USER_ID_EXACT_PATTERN.fullmatch(token):
        return False
    if not _VOICE_ID_EXACT_PATTERN.fullmatch(token):
        return False
    has_alpha = any(char.isalpha() for char in token)
    has_digit = any(char.isdigit() for char in token)
    return has_alpha and has_digit


def _extract_voice_id_from_url(parsed) -> str | None:
    query = parse_qs(parsed.query or "")
    for key in ("voice_id", "voiceId", "id"):
        candidate = str((query.get(key) or [""])[0]).strip()
        if _is_voice_id_candidate(candidate):
            return candidate

    segments = [segment.strip() for segment in (parsed.path or "").split("/") if segment.strip()]
    if not segments:
        return None
    lowered_segments = [segment.lower() for segment in segments]

    # Shared voice links are commonly represented as:
    # /app/voice-lab/share/{public_user_id}/{voice_id}
    for idx, segment in enumerate(lowered_segments):
        if segment != "share":
            continue
        if idx + 2 < len(segments):
            maybe_public_user_id = segments[idx + 1]
            maybe_voice_id = segments[idx + 2]
            if _PUBLIC_USER_ID_EXACT_PATTERN.fullmatch(maybe_public_user_id) and _is_voice_id_candidate(maybe_voice_id):
                return maybe_voice_id
        if idx + 1 < len(segments):
            maybe_voice_id = segments[idx + 1]
            if _is_voice_id_candidate(maybe_voice_id):
                return maybe_voice_id

    # API path shape:
    # /v1/voices/add/{public_user_id}/{voice_id}
    for idx in range(len(segments) - 1):
        maybe_public_user_id = segments[idx]
        maybe_voice_id = segments[idx + 1]
        if _PUBLIC_USER_ID_EXACT_PATTERN.fullmatch(maybe_public_user_id) and _is_voice_id_candidate(maybe_voice_id):
            return maybe_voice_id

    # Fallback: rightmost segment that looks like a voice id.
    for segment in reversed(segments):
        if _is_voice_id_candidate(segment):
            return segment

    return None


def extract_elevenlabs_voice_id(raw: Any) -> str | None:
    value = str(raw or "").strip()
    if not value:
        return None

    if _is_voice_id_candidate(value):
        return value

    if _looks_like_url(value):
        try:
            parsed = urlparse(value)
        except Exception:
            parsed = None
        if parsed is not None:
            parsed_candidate = _extract_voice_id_from_url(parsed)
            if parsed_candidate:
                return parsed_candidate

    token_candidates = [token.strip() for token in re.split(r"[^A-Za-z0-9_-]+", value) if token.strip()]
    for token in reversed(token_candidates):
        if _is_voice_id_candidate(token):
            return token

    return None


def normalize_elevenlabs_voice_id(raw: Any) -> str:
    """Normalize to voice id when possible; otherwise keep original trimmed value."""
    value = str(raw or "").strip()
    return extract_elevenlabs_voice_id(value) or value


class ElevenLabsTTSProvider(BaseTTSProvider):
    """ElevenLabs text-to-speech provider."""

    DEFAULT_MODEL = "eleven_multilingual_v2"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        default_voice: str | None = None,
        model: str | None = None,
        voice_settings: dict[str, Any] | None = None,
    ) -> None:
        self.api_key = APIKeyManager.get_api_key_sync("elevenlabs", api_key=api_key, api_key_env="ELEVENLABS_API_KEY")
        self.default_voice = default_voice or os.getenv("ELEVENLABS_VOICE_ID")
        self.model = model or os.getenv("ELEVENLABS_MODEL_ID", self.DEFAULT_MODEL)
        self.voice_settings = voice_settings or {}
        self.api_base = os.getenv("ELEVENLABS_API_BASE", "https://api.elevenlabs.io")

        if not self.api_key:
            raise RuntimeError("ElevenLabs API key is required for TTS synthesis")

    async def _resolve_voice_id_by_name(self, voice_name: str, api_key: str) -> str | None:
        name = str(voice_name or "").strip()
        if not name:
            return None
        if _looks_like_url(name):
            return None
        try:
            voices = await self.get_available_voices(api_key=api_key)
        except Exception as exc:  # pragma: no cover - network failure fallback
            logger.debug("Failed to resolve ElevenLabs voice name by API lookup: %s", exc)
            return None

        lowered_name = name.casefold()
        for voice in voices:
            candidate_name = str(voice.get("name") or "").strip()
            candidate_voice_id = str(voice.get("voice_id") or "").strip()
            if candidate_name and candidate_name.casefold() == lowered_name and _is_voice_id_candidate(candidate_voice_id):
                return candidate_voice_id
        return None

    async def get_voice_page(
        self,
        api_key: Any | None = None,
        *,
        search: str | None = None,
        page_size: int = 100,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        """Fetch one deterministic page from the official ElevenLabs voice catalog."""
        key = api_key or self.api_key
        if not key:
            raise RuntimeError("ElevenLabs API key is required")
        try:
            normalized_page_size = max(1, min(int(page_size), 100))
        except (TypeError, ValueError):
            normalized_page_size = 100
        params: dict[str, Any] = {
            "page_size": normalized_page_size,
            "sort": "name",
            "sort_direction": "asc",
        }
        normalized_search = str(search or "").strip()
        if normalized_search:
            params["search"] = normalized_search
        normalized_page_token = str(page_token or "").strip()
        if normalized_page_token:
            params["next_page_token"] = normalized_page_token
        url = f"{self.api_base.rstrip('/')}/v2/voices"
        headers = {"xi-api-key": key, "Accept": "application/json"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url, headers=headers, params=params) as response:
                if response.status != 200:
                    error_text = await response.text()
                    raise ElevenLabsAPIError(status=response.status, response_text=error_text)
                data = await response.json()
        if not isinstance(data, dict):
            data = {}
        raw_voices = data.get("voices")
        return {
            "voices": [dict(item) for item in raw_voices if isinstance(item, dict)] if isinstance(raw_voices, list) else [],
            "has_more": bool(data.get("has_more")),
            "next_page_token": str(data.get("next_page_token") or "").strip() or None,
        }


    async def get_available_voices(
        self,
        api_key: Any | None = None,
        *,
        search: str | None = None,
        page_size: int = 100,
        page_token: str | None = None,
    ) -> list[dict[str, Any]]:
        """Get voices through the official paginated ``GET /v2/voices`` catalog."""
        voices: list[dict[str, Any]] = []
        next_page_token = page_token
        while True:
            page = await self.get_voice_page(
                api_key=api_key,
                search=search,
                page_size=page_size,
                page_token=next_page_token,
            )
            voices.extend(page["voices"])
            next_page_token = page.get("next_page_token")
            if not page.get("has_more") or not next_page_token:
                break
        return voices

    async def get_available_models(self, api_key: str | None = None) -> list[dict[str, Any]]:
        """
        Get available TTS models from ElevenLabs API.

        Args:
            api_key: Optional API key override (if not using instance key)

        Returns:
            List of model metadata dictionaries

        Raises:
            RuntimeError: If API request fails
        """
        key = api_key or self.api_key
        if not key:
            raise RuntimeError("ElevenLabs API key is required")

        url = f"{self.api_base.rstrip('/')}/v1/models"
        headers = {"xi-api-key": key, "Accept": "application/json"}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url, headers=headers) as response:
                if response.status != 200:
                    error_text = await response.text()
                    raise ElevenLabsAPIError(status=response.status, response_text=error_text)

                data = await response.json()
                return data

    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        if not text:
            return

        raw_voice = (
            kwargs.get("voice_name") or kwargs.get("voiceName") or kwargs.get("default_voice") or self.default_voice
        )
        voice_id = normalize_elevenlabs_voice_id(raw_voice)

        if not voice_id:
            logger.error(
                "ElevenLabs TTS voice_id missing: model=%s has_instance_default_voice=%s has_voice_name=%s has_voiceName=%s has_default_voice_kwarg=%s",
                self.model,
                bool(self.default_voice),
                bool(kwargs.get("voice_name")),
                bool(kwargs.get("voiceName")),
                bool(kwargs.get("default_voice")),
            )
            raise RuntimeError("ElevenLabs voice_id must be provided")

        api_key = kwargs.get("api_key") or self.api_key
        if not api_key:
            raise RuntimeError("ElevenLabs API key must be provided")

        if not _is_voice_id_candidate(voice_id):
            resolved_voice_id = await self._resolve_voice_id_by_name(voice_id, api_key)
            if resolved_voice_id:
                voice_id = resolved_voice_id

        if _looks_like_url(raw_voice) and not _is_voice_id_candidate(voice_id):
            raise RuntimeError(
                "ElevenLabs voice link parsing failed. Please provide a valid Voice ID or share link containing voice_id."
            )

        model_id = kwargs.get("model") or self.model or self.DEFAULT_MODEL
        voice_settings = kwargs.get("voice_settings") or self.voice_settings or {}
        chunk_size = int(kwargs.get("chunk_size", 32 * 1024))

        payload: dict[str, Any] = {
            "text": text,
            "model_id": model_id,
            "voice_settings": voice_settings,
        }

        optimize_level = kwargs.get("optimize_streaming_latency")
        params = {"output_format": kwargs.get("output_format", "mp3_44100_128")}
        if optimize_level is not None:
            params["optimize_streaming_latency"] = optimize_level

        url = f"{self.api_base.rstrip('/')}/v1/text-to-speech/{voice_id}/stream"

        headers = {
            "xi-api-key": api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            logger.debug(
                "ElevenLabs TTS request",
                extra={
                    "voice_id": voice_id,
                    "model_id": model_id,
                    "optimize_streaming_latency": optimize_level,
                },
            )
            async with session.post(url, headers=headers, json=payload, params=params) as response:
                if response.status != 200:
                    try:
                        error_payload = await response.text()
                    except Exception:  # pragma: no cover - network error fallback
                        error_payload = ""
                    logger.error("ElevenLabs TTS error %s: %s", response.status, error_payload)
                    raise RuntimeError(f"ElevenLabs TTS API error {response.status}: {error_payload}")

                async for chunk in response.content.iter_chunked(chunk_size):
                    if chunk:
                        yield bytes(chunk)
                    else:  # pragma: no cover - network pause
                        await asyncio.sleep(0)
