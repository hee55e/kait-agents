"""Realtime music generation provider interfaces."""

from __future__ import annotations

import base64
import binascii
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class WeightedPrompt(BaseModel):
    """Normalized weighted prompt contract for realtime music steering."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    text: str
    weight: float

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("WeightedPrompt.text must not be empty")
        return text

    @field_validator("weight")
    @classmethod
    def _validate_weight(cls, value: float) -> float:
        if value == 0:
            raise ValueError("WeightedPrompt.weight must not be 0")
        return float(value)


class MusicGenerationConfig(BaseModel):
    """Normalized config contract for realtime music generation."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    guidance: float | None = None
    bpm: int | None = None
    density: float | None = None
    brightness: float | None = None
    scale: str | None = None
    mute_bass: bool | None = Field(default=None, alias="muteBass")
    mute_drums: bool | None = Field(default=None, alias="muteDrums")
    only_bass_and_drums: bool | None = Field(default=None, alias="onlyBassAndDrums")
    music_generation_mode: str | None = Field(default=None, alias="musicGenerationMode")
    temperature: float | None = None
    top_k: int | None = Field(default=None, alias="topK")
    seed: int | None = None
    audio_format: str | None = Field(default="pcm16", alias="audioFormat")
    sample_rate_hz: int | None = Field(default=48000, alias="sampleRateHz")


class MusicGenerationAudioChunk(BaseModel):
    """Normalized chunk emitted by realtime music sessions."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    data: bytes
    mime_type: str = "audio/pcm"
    sample_rate_hz: int = 48000
    channels: int = 2
    bit_depth: int = 16


class MusicGenerationEvent(BaseModel):
    """Normalized event emitted by realtime music sessions."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    audio_chunks: list[MusicGenerationAudioChunk] = Field(default_factory=list)
    filtered_prompt: str | None = None
    raw_message: Any | None = None


def coerce_weighted_prompts(prompts: list[WeightedPrompt | dict[str, Any]]) -> list[WeightedPrompt]:
    """Normalize weighted prompt inputs."""

    return [prompt if isinstance(prompt, WeightedPrompt) else WeightedPrompt.model_validate(prompt) for prompt in prompts]


def coerce_music_generation_config(config: MusicGenerationConfig | dict[str, Any]) -> MusicGenerationConfig:
    """Normalize music generation config input."""

    return config if isinstance(config, MusicGenerationConfig) else MusicGenerationConfig.model_validate(config)


def decode_audio_chunk_data(data: Any) -> bytes:
    """Normalize raw SDK audio payloads into bytes."""

    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return bytes(data)
    if isinstance(data, str) and data:
        try:
            return base64.b64decode(data)
        except (ValueError, binascii.Error):
            return data.encode("utf-8")
    return b""


class BaseMusicGenerationSession(ABC):
    """Abstract session interface for realtime music generation runtimes."""

    @abstractmethod
    async def set_weighted_prompts(self, prompts: list[WeightedPrompt | dict[str, Any]]) -> None:
        raise NotImplementedError

    @abstractmethod
    async def set_music_generation_config(self, config: MusicGenerationConfig | dict[str, Any]) -> None:
        raise NotImplementedError

    @abstractmethod
    async def play(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def pause(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def reset_context(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def receive(self):
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        raise NotImplementedError

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()


class BaseMusicGenerationProvider(ABC):
    """Abstract provider interface for realtime music generation."""

    @abstractmethod
    async def connect(self, **kwargs: Any) -> BaseMusicGenerationSession:
        raise NotImplementedError
