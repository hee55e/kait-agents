"""Generic STT provider for OpenAI-compatible APIs (including Groq and OpenAI)."""

from __future__ import annotations

import io
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from kait_os_main.core.stt_direct.base import BaseSTTProvider, STTResult

logger = logging.getLogger(__name__)

_WHISPER_MODEL = "whisper-1"
_DIARIZE_MODEL = "gpt-4o-transcribe-diarize"
# Current recommended file-transcription model. It replaces the singular
# `language` hint with a `languages` list and returns detected languages.
_GPT_TRANSCRIBE_MODEL = "gpt-transcribe"
_GPT4O_TRANSCRIBE_MODELS = {
    "gpt-4o-mini-transcribe",
    "gpt-4o-transcribe",
}


class GenericSTTProvider(BaseSTTProvider):
    """
    Generic STT provider for OpenAI-compatible transcription APIs.

    Supports:
    - OpenAI transcription and translation APIs
    - Groq Whisper (large-v3, large-v3-turbo)
    - Any OpenAI-compatible transcription endpoint

    Usage:
        # Groq
        stt = GenericSTTProvider(
            base_url="https://api.groq.com/openai/v1",
            api_key="gsk_...",
            model="whisper-large-v3"
        )

        # OpenAI
        stt = GenericSTTProvider(
            api_key="sk-...",  # base_url defaults to OpenAI
            model="gpt-4o-mini-transcribe"
        )
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "gpt-4o-mini-transcribe",
        temperature: float = 0.0,
        response_format: str | None = None,
        language: str | None = None,
        prompt: str | None = None,
        task: str = "transcription",
    ) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.base_url = base_url or "https://api.openai.com/v1"
        self.model = model
        self.temperature = temperature
        self.response_format = response_format
        self.language = language
        self.prompt = prompt
        self.task = task
        self._client = None

    @property
    def client(self):
        """Lazy-init HTTP client."""
        if self._client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError:
                raise ImportError("openai package required for GenericSTTProvider. Install with: pip install openai")

            self._client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                **({"max_retries": 0, "timeout": 90.0} if self.model == _GPT_TRANSCRIBE_MODEL else {}),
            )
        return self._client

    async def transcribe(self, audio_bytes: bytes, **kwargs: Any) -> STTResult:
        """Transcribe audio using OpenAI-compatible API."""
        audio_format = kwargs.get("audio_format", "wav")
        suffix = f".{audio_format}" if audio_format and audio_format != "unknown" else ".wav"
        request_meta = {
            "model": kwargs.get("model", self.model),
            "task": kwargs.get("task", self.task),
        }

        try:
            # The SDK needs a file name for multipart, not a plaintext temp file.
            with io.BytesIO(audio_bytes) as audio_file:
                audio_file.name = f"recording{suffix}"
                request_kwargs = self._build_request_kwargs(audio_file=audio_file, **kwargs)
                request_meta = {
                    "model": request_kwargs.get("model", self.model),
                    "task": request_kwargs.get("_task", self.task),
                }
                task = str(request_kwargs.pop("_task"))
                if task == "translation":
                    transcription = await self.client.audio.translations.create(**request_kwargs)
                else:
                    transcription = await self.client.audio.transcriptions.create(**request_kwargs)

            return self._normalize_result(transcription, fallback_language=request_kwargs.get("language"))

        except Exception as exc:
            logger.error(
                "GenericSTT transcription failed (model=%s, task=%s, error_type=%s)",
                request_meta.get("model", self.model),
                request_meta.get("task", self.task),
                type(exc).__name__,
            )
            raise

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            await client.close()

    @staticmethod
    def _coerce_optional_string(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    @staticmethod
    def _extract_field(value: Any, field: str) -> Any:
        if isinstance(value, dict):
            return value.get(field)
        return getattr(value, field, None)

    @staticmethod
    def _normalize_task(value: Any) -> str:
        normalized = str(value or "transcription").strip().lower()
        if normalized in {"translate", "translation"}:
            return "translation"
        return "transcription"

    @staticmethod
    def _normalize_list_of_dicts(value: Any) -> list[dict[str, Any]] | None:
        if not isinstance(value, (list, tuple)):
            return None

        normalized_items: list[dict[str, Any]] = []
        for item in value:
            if isinstance(item, dict):
                normalized_items.append(item)
                continue
            if hasattr(item, "model_dump"):
                dumped = item.model_dump()
                if isinstance(dumped, dict):
                    normalized_items.append(dumped)
                continue
            try:
                coerced = dict(item)
            except (TypeError, ValueError):
                continue
            normalized_items.append(coerced)

        return normalized_items or None

    @classmethod
    def _normalize_raw_response(cls, response: Any) -> dict[str, Any] | None:
        if isinstance(response, dict):
            return response
        if hasattr(response, "model_dump"):
            dumped = response.model_dump()
            if isinstance(dumped, dict):
                return dumped
        if isinstance(response, str):
            return {"text": response}
        return None

    @staticmethod
    def _normalize_string_list(value: Any) -> list[str] | None:
        if isinstance(value, str):
            normalized = value.strip()
            return [normalized] if normalized else None
        if not isinstance(value, (list, tuple, set)):
            return None
        items = [str(item).strip() for item in value if str(item).strip()]
        return items or None

    @staticmethod
    def _is_diarize_model(model: str) -> bool:
        return model == _DIARIZE_MODEL

    def _is_groq_endpoint(self) -> bool:
        endpoint = urlsplit(self.base_url)
        return (endpoint.scheme == "https" and endpoint.hostname == "api.groq.com"
                and endpoint.port in {None, 443} and endpoint.path.rstrip("/") == "/openai/v1")

    def _is_groq_whisper(self, model: str) -> bool:
        return self._is_groq_endpoint() and model in {"whisper-large-v3", "whisper-large-v3-turbo"}

    def _supports_prompt(self, model: str) -> bool:
        return (
            model == _WHISPER_MODEL
            or model in _GPT4O_TRANSCRIBE_MODELS
            or model == _GPT_TRANSCRIBE_MODEL
            or self._is_groq_whisper(model)
        )

    @staticmethod
    def _supports_languages(model: str) -> bool:
        """gpt-transcribe takes a `languages` list and rejects the singular `language` field."""
        return model == _GPT_TRANSCRIBE_MODEL

    @staticmethod
    def _normalize_language_list(value: Any) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            items: list[Any] = [value]
        elif isinstance(value, (list, tuple, set)):
            items = list(value)
        else:
            raise ValueError("languages must be a list of language codes")
        normalized = [str(item).strip() for item in items if str(item).strip()]
        return normalized or None

    @staticmethod
    def _supports_include(model: str) -> bool:
        return model in _GPT4O_TRANSCRIBE_MODELS

    def _supports_timestamp_granularities(self, model: str, task: str) -> bool:
        return (model == _WHISPER_MODEL or self._is_groq_whisper(model)) and task == "transcription"

    def _supports_temperature(self, model: str) -> bool:
        return model == _WHISPER_MODEL or self._is_groq_whisper(model)

    def _resolve_response_format(
        self,
        *,
        model: str,
        task: str,
        explicit_response_format: Any,
        timestamp_granularities: list[str] | None,
    ) -> str:
        configured = self._coerce_optional_string(explicit_response_format)
        if configured is None:
            configured = self._coerce_optional_string(self.response_format)
        if configured is not None:
            return configured
        if self._is_diarize_model(model):
            return "diarized_json"
        if timestamp_granularities and self._supports_timestamp_granularities(model, task):
            return "verbose_json"
        return "json"

    def _resolve_include(self, **kwargs: Any) -> list[str] | None:
        include = self._normalize_string_list(kwargs.get("include"))
        if include:
            return include
        include_logprobs = kwargs.get("include_logprobs")
        if include_logprobs is True:
            return ["logprobs"]
        if isinstance(include_logprobs, str) and include_logprobs.strip().lower() in {"1", "true", "yes", "on"}:
            return ["logprobs"]
        return None

    def _build_extra_body(
        self,
        *,
        model: str,
        languages: list[str] | None,
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        extra_body = kwargs.get("extra_body")
        normalized_extra_body = dict(extra_body) if isinstance(extra_body, dict) else {}

        if self._is_diarize_model(model):
            known_speaker_names = self._normalize_string_list(kwargs.get("known_speaker_names"))
            known_speaker_references = self._normalize_string_list(kwargs.get("known_speaker_references"))
            if known_speaker_names:
                normalized_extra_body["known_speaker_names"] = known_speaker_names
            if known_speaker_references:
                normalized_extra_body["known_speaker_references"] = known_speaker_references

        if self._supports_languages(model):
            # Documented gpt-transcribe-only context fields; both travel in the
            # request body rather than as typed SDK parameters.
            keywords = self._normalize_string_list(kwargs.get("keywords"))
            if keywords:
                normalized_extra_body["keywords"] = keywords
            if languages:
                normalized_extra_body["languages"] = languages

        return normalized_extra_body or None

    def _build_request_kwargs(self, *, audio_file: Any, **kwargs: Any) -> dict[str, Any]:
        task = self._normalize_task(kwargs.get("task", self.task))
        model = self._coerce_optional_string(kwargs.get("model")) or self.model
        if self._is_groq_endpoint() and model == "distil-whisper-large-v3-en":
            raise ValueError("Groq distil-whisper-large-v3-en retired on 2025-08-23; choose whisper-large-v3 or whisper-large-v3-turbo explicitly.")
        if task == "translation" and not (model == _WHISPER_MODEL or (self._is_groq_whisper(model) and model == "whisper-large-v3")):
            raise ValueError("Translations require whisper-1 or Groq whisper-large-v3; turbo/custom dialect translation is not admitted.")

        language = self._coerce_optional_string(kwargs.get("language"))
        if language is None:
            language = self._coerce_optional_string(self.language)

        prompt = self._coerce_optional_string(kwargs.get("prompt"))
        if prompt is None:
            prompt = self._coerce_optional_string(self.prompt)

        timestamp_granularities = self._normalize_string_list(
            kwargs.get("timestamp_granularities") or kwargs.get("timestamp_granularities[]")
        )
        response_format = self._resolve_response_format(
            model=model,
            task=task,
            explicit_response_format=kwargs.get("response_format"),
            timestamp_granularities=timestamp_granularities,
        )

        languages = self._normalize_language_list(kwargs.get("languages"))
        if languages is None and self._supports_languages(model) and language is not None:
            # gpt-transcribe replaces the singular hint with a list.
            languages = [language]
        if languages is not None and not self._supports_languages(model):
            raise ValueError("languages is only supported by gpt-transcribe; use language for this model")

        request_kwargs: dict[str, Any] = {
            "_task": task,
            "file": audio_file,
            "model": model,
        }
        if not self._supports_languages(model):
            request_kwargs["response_format"] = response_format
        elif str(response_format or "").strip().lower() not in {"", "json"}:
            # srt/vtt/verbose_json remain deprecated whisper-1 capabilities.
            raise ValueError("gpt-transcribe returns JSON transcripts; srt/vtt/verbose_json require whisper-1")

        if task == "transcription" and language is not None and not self._supports_languages(model):
            request_kwargs["language"] = language

        if self._supports_temperature(model):
            request_kwargs["temperature"] = kwargs.get("temperature", self.temperature)

        if prompt is not None and self._supports_prompt(model):
            request_kwargs["prompt"] = prompt

        if timestamp_granularities and self._supports_timestamp_granularities(model, task):
            request_kwargs["timestamp_granularities"] = timestamp_granularities

        include = self._resolve_include(**kwargs)
        if include and task == "transcription" and self._supports_include(model):
            request_kwargs["include"] = include

        if self._is_diarize_model(model):
            request_kwargs["chunking_strategy"] = kwargs.get("chunking_strategy", "auto")

        extra_body_kwargs = dict(kwargs)
        extra_body_kwargs.pop("languages", None)
        extra_body = self._build_extra_body(model=model, languages=languages, **extra_body_kwargs)
        if extra_body:
            request_kwargs["extra_body"] = extra_body

        return request_kwargs

    def _normalize_result(self, response: Any, *, fallback_language: str | None) -> STTResult:
        raw_response = self._normalize_raw_response(response)

        text = response if isinstance(response, str) else self._extract_field(response, "text")
        if text is None and isinstance(raw_response, dict):
            text = raw_response.get("text")
        if not isinstance(text, str):
            raise ValueError("GenericSTT returned an invalid text response format")
        # An explicit empty string is valid silence; missing/non-string text is not.

        segments = self._normalize_list_of_dicts(self._extract_field(response, "segments"))
        if segments is None and isinstance(raw_response, dict):
            segments = self._normalize_list_of_dicts(raw_response.get("segments"))

        words = self._normalize_list_of_dicts(self._extract_field(response, "words"))
        if words is None and isinstance(raw_response, dict):
            words = self._normalize_list_of_dicts(raw_response.get("words"))

        logprobs = self._normalize_list_of_dicts(self._extract_field(response, "logprobs"))
        if logprobs is None and isinstance(raw_response, dict):
            logprobs = self._normalize_list_of_dicts(raw_response.get("logprobs"))

        language = self._extract_field(response, "language")
        if language is None and isinstance(raw_response, dict):
            language = raw_response.get("language")
        if language is None:
            language = fallback_language

        duration = self._extract_field(response, "duration")
        if duration is None and isinstance(raw_response, dict):
            duration = raw_response.get("duration")

        return STTResult(
            text=text,
            language=language,
            duration=duration,
            segments=segments,
            words=words,
            logprobs=logprobs,
            raw_response=raw_response,
        )
