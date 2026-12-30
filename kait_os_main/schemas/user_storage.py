"""Schemas for user storage API."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class StoredToolSummary(BaseModel):
    """Summary information for tools stored on disk."""

    namespace: str
    name: str
    category: str
    description: str | None = None
    modified: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoredToolListResponse(BaseModel):
    """Wrapper for tool listing."""

    tools: list[StoredToolSummary]


class ToolFileResponse(BaseModel):
    """Detailed tool file payload."""

    category: str
    name: str
    path: str
    definition: dict[str, Any]


class ToolCreateRequest(BaseModel):
    """Payload for creating a stored tool."""

    category: str
    name: str
    definition: dict[str, Any]


class ToolUpdateRequest(BaseModel):
    """Payload for updating a stored tool."""

    definition: dict[str, Any]
