"""User-owned connector snapshots; independent of following AI ConnectorProfiles."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SnapshotContents(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_tools: list[str] = Field(default_factory=list, max_length=512)
    connector_configs: dict[str, Any] = Field(default_factory=dict)
    tool_exposure_policy: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)


class PresetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    contents: SnapshotContents
    source_processor_id: UUID | None = None


class PresetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    contents: SnapshotContents | None = None
    source_processor_id: UUID | None = None


class PresetDefault(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: UUID | None


class PresetPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: UUID | None = None
    contents: SnapshotContents | None = None
    target: SnapshotContents | None = None
    mode: Literal["merge", "replace"] = "merge"


class PresetCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    processor_id: UUID
    ai_instance_id: UUID | None = None
    node_id: str | None = Field(default=None, min_length=1, max_length=255)


class SnapshotIssue(BaseModel):
    path: str
    code: str


class SnapshotResult(BaseModel):
    contents: SnapshotContents
    exclusions: list[SnapshotIssue] = Field(default_factory=list)
    warnings: list[SnapshotIssue] = Field(default_factory=list)


class PresetRecord(SnapshotResult):
    preset_id: UUID
    name: str
    description: str | None = None
    created_at: str
    updated_at: str


class PresetCollection(BaseModel):
    presets: list[PresetRecord]
    default_preset_id: UUID | None = None
