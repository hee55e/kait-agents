"""Canonical bounded Tool Fold exposure policy contract."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kait_os_main.core.common.canonical_json import canonical_digest

ToolExposureMode = Literal["expanded", "folded"]
ToolExposureOverride = Literal["inherit", "expanded", "folded"]


def _normalize_mode_mapping(value: Any, *, field_name: str) -> Any:
    if not isinstance(value, dict):
        return value
    normalized: dict[str, Any] = {}
    for raw_key, raw_mode in value.items():
        if not isinstance(raw_key, str):
            raise ValueError(f"{field_name} keys must be strings")
        key = raw_key.strip()
        if not key:
            raise ValueError(f"{field_name} keys must not be empty")
        if len(key) > 512:
            raise ValueError(f"{field_name} keys must be at most 512 characters")
        if key in normalized and normalized[key] != raw_mode:
            raise ValueError(f"{field_name} contains conflicting normalized key '{key}'")
        normalized[key] = raw_mode
    return dict(sorted(normalized.items()))


class ToolExposureBindingDefaults(BaseModel):
    """Default exposure for evidence-backed native and external static tools."""

    native: ToolExposureMode = "expanded"
    external: ToolExposureMode = "folded"

    model_config = ConfigDict(extra="forbid")


class ToolExposurePolicy(BaseModel):
    """Processor-owned provider exposure policy; never a tool permission owner.

    ``policy_revision`` is server-derived from the normalized policy. A client may
    round-trip a previously projected value, but it is never trusted as input.
    Absence of this object preserves the historical all-expanded behavior.
    """

    schema_version: Literal[1] = 1
    binding_defaults: ToolExposureBindingDefaults = Field(default_factory=ToolExposureBindingDefaults)
    connector_defaults: dict[str, ToolExposureMode] = Field(default_factory=dict, max_length=1024)
    tool_overrides: dict[str, ToolExposureOverride] = Field(default_factory=dict, max_length=2048)
    compatibility_expanded_tools: list[str] = Field(default_factory=list, max_length=2048)

    max_folded_tools: int = Field(default=64, ge=1, le=256)
    max_schema_bytes: int = Field(default=65536, ge=1024, le=262144)
    max_description_chars: int = Field(default=4000, ge=128, le=8000)

    # Accepted only for response round-trips; recomputed in ``derive_policy_revision``.
    policy_revision: str = Field(default="", max_length=128)

    model_config = ConfigDict(extra="forbid")

    @field_validator("connector_defaults", mode="before")
    @classmethod
    def normalize_connector_defaults(cls, value: Any) -> Any:
        return _normalize_mode_mapping(value, field_name="connector_defaults")

    @field_validator("tool_overrides", mode="before")
    @classmethod
    def normalize_tool_overrides(cls, value: Any) -> Any:
        return _normalize_mode_mapping(value, field_name="tool_overrides")

    @field_validator("compatibility_expanded_tools", mode="before")
    @classmethod
    def normalize_compatibility_expanded_tools(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        normalized: set[str] = set()
        for raw_name in value:
            if not isinstance(raw_name, str):
                raise ValueError("compatibility_expanded_tools entries must be strings")
            name = raw_name.strip()
            if not name:
                continue
            if len(name) > 512:
                raise ValueError("compatibility_expanded_tools entries must be at most 512 characters")
            normalized.add(name)
        return sorted(normalized)

    def revision_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"policy_revision"})

    @model_validator(mode="after")
    def derive_policy_revision(self) -> "ToolExposurePolicy":
        object.__setattr__(self, "policy_revision", canonical_digest(self.revision_payload()))
        return self
