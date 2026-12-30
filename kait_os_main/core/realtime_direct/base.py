"""Realtime provider/session base contracts for voice-agent runtimes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RealtimeAudioFormat(BaseModel):
    """Normalized audio transport format for realtime sessions."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    encoding: str = "pcm16"
    sample_rate_hz: int = Field(default=16000, alias="sampleRateHz")
    channels: int = 1
    mime_type: str = Field(default="audio/pcm", alias="mimeType")


class RealtimeTurnDetectionConfig(BaseModel):
    """Normalized turn/interruption config inspired by voice-agent runtimes."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    mode: str | None = None
    allow_interruptions: bool | None = Field(default=None, alias="allowInterruptions")
    min_interruption_duration: float | None = Field(default=None, alias="minInterruptionDuration")
    min_endpointing_delay: float | None = Field(default=None, alias="minEndpointingDelay")
    max_endpointing_delay: float | None = Field(default=None, alias="maxEndpointingDelay")
    preemptive_generation: bool | None = Field(default=None, alias="preemptiveGeneration")


class RealtimeSessionConfig(BaseModel):
    """Provider-agnostic realtime session config."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    provider: str
    model: str | None = None
    voice: str | None = None
    stt_model: str | None = Field(default=None, alias="sttModel")
    tts_model: str | None = Field(default=None, alias="ttsModel")
    audio_format: RealtimeAudioFormat = Field(default_factory=RealtimeAudioFormat, alias="audioFormat")
    turn_detection: RealtimeTurnDetectionConfig | None = Field(default=None, alias="turnDetection")
    metadata: dict[str, Any] = Field(default_factory=dict)


class RealtimeTranscriptEvent(BaseModel):
    """Normalized transcript event emitted by realtime sessions."""

    model_config = ConfigDict(extra="allow")

    role: str = "assistant"
    text: str = ""
    is_final: bool = False
    confidence: float | None = None


class RealtimeAudioEvent(BaseModel):
    """Normalized audio event emitted by realtime sessions."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    audio: bytes = b""
    format: RealtimeAudioFormat = Field(default_factory=RealtimeAudioFormat)


class RealtimeSessionEvent(BaseModel):
    """Unified event envelope for provider-native realtime streams."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    event_type: str
    transcript: RealtimeTranscriptEvent | None = None
    audio: RealtimeAudioEvent | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    raw_event: Any | None = None


def coerce_realtime_audio_format(value: RealtimeAudioFormat | dict[str, Any] | None) -> RealtimeAudioFormat:
    if value is None:
        return RealtimeAudioFormat()
    return value if isinstance(value, RealtimeAudioFormat) else RealtimeAudioFormat.model_validate(value)


def coerce_turn_detection_config(
    value: RealtimeTurnDetectionConfig | dict[str, Any] | None,
) -> RealtimeTurnDetectionConfig | None:
    if value is None:
        return None
    return value if isinstance(value, RealtimeTurnDetectionConfig) else RealtimeTurnDetectionConfig.model_validate(value)


def coerce_realtime_session_config(
    value: RealtimeSessionConfig | dict[str, Any],
) -> RealtimeSessionConfig:
    if isinstance(value, RealtimeSessionConfig):
        return value

    payload = dict(value)
    if "audio_format" in payload and "audioFormat" not in payload:
        payload["audioFormat"] = payload.pop("audio_format")
    if "turn_detection" in payload and "turnDetection" not in payload:
        payload["turnDetection"] = payload.pop("turn_detection")
    return RealtimeSessionConfig.model_validate(payload)


class BaseRealtimeSession(ABC):
    """Abstract realtime session interface."""

    @abstractmethod
    async def send_audio(self, audio: bytes, **kwargs: Any) -> None:
        raise NotImplementedError

    @abstractmethod
    async def send_text(self, text: str, **kwargs: Any) -> None:
        raise NotImplementedError

    @abstractmethod
    async def interrupt(self, *, reason: str | None = None) -> None:
        raise NotImplementedError

    @abstractmethod
    async def commit_turn(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def receive(self) -> AsyncIterator[RealtimeSessionEvent]:
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        raise NotImplementedError

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()


class BaseRealtimeProvider(ABC):
    """Abstract provider interface for realtime voice-agent transports."""

    @abstractmethod
    async def connect(
        self,
        config: RealtimeSessionConfig | dict[str, Any],
        **kwargs: Any,
    ) -> BaseRealtimeSession:
        raise NotImplementedError
