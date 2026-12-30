# 파일명: schemas/sandbox_node.py

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SandboxNodeBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: str | None = None
    node_type: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(
        default_factory=dict,
        description="Sandbox configuration including implementation, timeout_seconds, allowed_modules, max_memory_mb",
    )


class SandboxNodeCreate(SandboxNodeBase):
    pass


class SandboxNodeUpdate(SandboxNodeBase):
    pass


class SandboxNode(SandboxNodeBase):
    sandbox_node_id: UUID
    user_id: UUID | None

    model_config = ConfigDict(from_attributes=True)
