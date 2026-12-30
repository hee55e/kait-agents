"""Deterministic ContextBuilder size-policy configuration contracts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ContextSizeSourceOverflow = Literal["truncate_middle", "drop", "error"]
ContextSizeLaneOverflow = Literal["drop_oldest", "error"]
ContextSizeOverflow = ContextSizeSourceOverflow | ContextSizeLaneOverflow

CONTEXT_SIZE_POLICY_LANE_ORDER = (
    "system_prompt_parts",
    "history_parts",
    "pre_input_context_parts",
    "late_context_parts",
)
CONTEXT_SIZE_POLICY_LANES = frozenset(CONTEXT_SIZE_POLICY_LANE_ORDER)


class _ContextSizeRuleBase(BaseModel):
    """Shared positive token-cap contract."""

    model_config = ConfigDict(extra="forbid")

    max_tokens: int | None = Field(default=None, gt=0)

    @field_validator("max_tokens", mode="before")
    @classmethod
    def normalize_zero_token_cap(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("context_size_policy max_tokens must be an integer, not a boolean")
        if value == 0:
            return None
        return value


class ContextSizeSourceRule(_ContextSizeRuleBase):
    """Per-source policy; string truncation is allowed at this narrow scope."""

    overflow: ContextSizeSourceOverflow = "truncate_middle"


class ContextSizeLaneRule(_ContextSizeRuleBase):
    """Per-lane policy; overflow removes oldest whole ContextParts only."""

    overflow: ContextSizeLaneOverflow = "drop_oldest"


class ContextSizePolicyConfig(BaseModel):
    """Processor-owned lane/source ContextBuilder size policy.

    ``user_prompt_parts`` is intentionally not configurable here. Current user
    input is a protected singleton and must never be silently dropped or
    truncated by a generic ContextBuilder size policy.
    """

    model_config = ConfigDict(extra="forbid")

    version: Literal["v1"] = "v1"
    enabled: bool = True
    lanes: dict[str, ContextSizeLaneRule] = Field(default_factory=dict)
    sources: dict[str, ContextSizeSourceRule] = Field(default_factory=dict)

    @field_validator("lanes", mode="before")
    @classmethod
    def validate_lane_names(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TypeError("context_size_policy.lanes must be an object")
        normalized: dict[str, Any] = {}
        for raw_name, rule in value.items():
            name = str(raw_name or "").strip()
            if name not in CONTEXT_SIZE_POLICY_LANES:
                raise ValueError(
                    "context_size_policy lane must be one of "
                    f"{sorted(CONTEXT_SIZE_POLICY_LANES)}; received {name!r}"
                )
            normalized[name] = rule
        return normalized

    @field_validator("sources", mode="before")
    @classmethod
    def normalize_source_names(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TypeError("context_size_policy.sources must be an object")
        normalized: dict[str, Any] = {}
        for raw_name, rule in value.items():
            name = str(raw_name or "").strip()
            if not name:
                raise ValueError("context_size_policy source names must be non-empty")
            normalized[name] = rule
        return normalized


__all__ = [
    "CONTEXT_SIZE_POLICY_LANE_ORDER",
    "CONTEXT_SIZE_POLICY_LANES",
    "ContextSizeLaneOverflow",
    "ContextSizeLaneRule",
    "ContextSizeOverflow",
    "ContextSizePolicyConfig",
    "ContextSizeSourceOverflow",
    "ContextSizeSourceRule",
]
