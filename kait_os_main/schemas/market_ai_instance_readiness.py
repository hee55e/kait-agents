"""Authenticated AI-instance-level market readiness overlay schemas."""

from __future__ import annotations

from typing import Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.schemas.market_readiness import (
    MarketProductReadiness,
    MarketReadinessOverallState,
    MarketReadinessProductRef,
)

MarketAIInstanceBindingState = Literal[
    "user_blocked",
    "ready_in_ai_instance",
    "prebuilt_tool_unbound",
    "custom_tool_binding_required",
    "no_bindable_processor",
    "manual_binding_required",
]

MARKET_AI_INSTANCE_BINDING_STATE_VALUES = frozenset(get_args(MarketAIInstanceBindingState))


class MarketAIInstanceReadinessSchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketAIInstanceRef(MarketAIInstanceReadinessSchemaBase):
    ai_instance_id: UUID
    name: str


class MarketAIProcessorBindingSummary(MarketAIInstanceReadinessSchemaBase):
    processor_id: UUID
    name: str
    processor_type: str
    matched_tool_refs: list[str] = Field(default_factory=list)
    missing_tool_refs: list[str] = Field(default_factory=list)


class MarketAIInstanceBindingReadinessBase(MarketAIInstanceReadinessSchemaBase):
    product: MarketReadinessProductRef
    user_readiness_state: MarketReadinessOverallState
    ai_binding_state: MarketAIInstanceBindingState
    declared_prebuilt_tool_refs: list[str] = Field(default_factory=list)
    generated_custom_tool_name: str | None = None
    generated_custom_tool_exists: bool = False
    matched_tool_refs: list[str] = Field(default_factory=list)
    unbound_tool_refs: list[str] = Field(default_factory=list)
    processor_summaries: list[MarketAIProcessorBindingSummary] = Field(default_factory=list)
    recommended_next_steps: list[str] = Field(default_factory=list)


class MarketAIInstanceProductReadiness(MarketAIInstanceBindingReadinessBase):
    ai_instance: MarketAIInstanceRef
    user_readiness: MarketProductReadiness


class MarketAIInstanceProductReadinessResponse(MarketAIInstanceReadinessSchemaBase):
    readiness: MarketAIInstanceProductReadiness


class MarketAIInstanceBulkReadinessRequest(MarketAIInstanceReadinessSchemaBase):
    slugs: list[str] = Field(default_factory=list)


class MarketAIInstanceBulkReadinessItem(MarketAIInstanceBindingReadinessBase):
    pass


class MarketAIInstanceBulkReadinessResponse(MarketAIInstanceReadinessSchemaBase):
    ai_instance: MarketAIInstanceRef
    requested_slugs: list[str] = Field(default_factory=list)
    total: int
    items: list[MarketAIInstanceBulkReadinessItem] = Field(default_factory=list)
