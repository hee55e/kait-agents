"""API contracts for Processor-owned named config presets."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.schemas.cognitive_architecture import ProcessorUnit


class ProcessorConfigPreset(BaseModel):
    preset_id: UUID
    name: str
    config: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(extra="forbid")


class ProcessorConfigPresetCollection(BaseModel):
    presets: list[ProcessorConfigPreset] = Field(default_factory=list)
    active_preset_id: UUID | None = None


class ProcessorConfigPresetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    config: dict[str, Any]

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Preset name must not be blank")
        return normalized


class ProcessorConfigPresetSaveCurrent(BaseModel):
    config: dict[str, Any]


class ProcessorConfigPresetRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Preset name must not be blank")
        return normalized


class ProcessorConfigPresetActivationResult(BaseModel):
    processor: ProcessorUnit
    presets: ProcessorConfigPresetCollection
