from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.core.world_direct.contracts import WORLD_ROUTES


WORLD_CAPABILITY_STATUSES: tuple[str, ...] = (
    "available",
    "configured_but_blocked",
    "supported_but_unconfigured",
    "unsupported",
)

SUPPORTED_WORLD_REASON_CODES: tuple[str, ...] = (
    "no_binding",
    "missing_required_env",
    "provider_dependency_missing",
    "runtime_unavailable",
    "unsupported_route",
    "selected_engine_unsupported_route",
    "storage_unavailable",
)


def normalize_binding_set_name(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("binding set name is required")
    return text.replace(" ", "_")


def normalize_world_route(value: str) -> str:
    text = str(value or "").strip().upper()
    if text not in WORLD_ROUTES:
        raise ValueError(f"unsupported world route: {value}")
    return text


def normalize_engine_id(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("engine_id is required")
    return text


class WorldBindingSetBase(BaseModel):
    name: str
    display_name: str | None = None
    description: str | None = None
    route_selections: dict[str, str] = Field(default_factory=dict)
    is_default: bool = False
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return normalize_binding_set_name(value)

    @model_validator(mode="after")
    def _validate_route_selections(self) -> "WorldBindingSetBase":
        normalized: dict[str, str] = {}
        for route, engine_id in (self.route_selections or {}).items():
            normalized[normalize_world_route(route)] = normalize_engine_id(engine_id)
        self.route_selections = normalized
        return self


class WorldBindingSetCreate(WorldBindingSetBase):
    pass


class WorldBindingSetUpdate(BaseModel):
    display_name: str | None = None
    description: str | None = None
    route_selections: dict[str, str] | None = None
    is_default: bool | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _validate_route_selections(self) -> "WorldBindingSetUpdate":
        if self.route_selections is None:
            return self
        normalized: dict[str, str] = {}
        for route, engine_id in self.route_selections.items():
            normalized[normalize_world_route(route)] = normalize_engine_id(engine_id)
        self.route_selections = normalized
        return self


class WorldBindingSet(WorldBindingSetBase):
    binding_set_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("binding_set_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class WorldCapabilityRow(BaseModel):
    path: str
    route: str
    operation: str
    status: Literal["available", "configured_but_blocked", "supported_but_unconfigured", "unsupported"]
    reason_code: str | None = None
    reason: str | None = None
    requires_approval: bool = False
    selected_engine: dict[str, object] | None = None
    resolved_route: dict[str, object] | None = None
    candidate_engines: list[dict[str, object]] = Field(default_factory=list)

    @field_validator("path", "route")
    @classmethod
    def _validate_route(cls, value: str) -> str:
        return normalize_world_route(value)

    @field_validator("reason_code")
    @classmethod
    def _validate_reason_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if text not in SUPPORTED_WORLD_REASON_CODES:
            raise ValueError(f"unsupported reason code: {value}")
        return text
