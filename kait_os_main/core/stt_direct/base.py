"""Speech-to-Text provider base interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel


class STTResult(BaseModel):
    """Normalized response returned by STT providers."""

    text: str
    language: str | None = None
    duration: float | None = None
    confidence: float | None = None
    segments: list[dict[str, Any]] | None = None
    words: list[dict[str, Any]] | None = None
    logprobs: list[dict[str, Any]] | None = None
    raw_response: dict[str, Any] | None = None


class BaseSTTProvider(ABC):
    """Abstract STT provider interface."""

    @abstractmethod
    async def transcribe(self, audio_bytes: bytes, **kwargs: Any) -> STTResult:
        """Transcribe audio data into text."""

        raise NotImplementedError
