"""Authenticated market action draft planning schemas."""

from __future__ import annotations

from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.schemas.market_ai_instance_readiness import MarketAIInstanceBindingState
from kait_os_main.schemas.market_readiness import (
    MarketConservativeAcquisitionHint,
    MarketReadinessOverallState,
)

MarketActionDraftState = Literal["already_ready", "actionable", "blocked"]
MarketActionStepType = Literal[
    "review_pricing_access",
    "add_env_var",
    "connect_connector",
    "bind_prebuilt_tool",
    "create_custom_tool",
    "bind_custom_tool",
    "add_bindable_processor",
    "manual_setup",
]

MARKET_ACTION_DRAFT_STATE_VALUES = frozenset(get_args(MarketActionDraftState))
MARKET_ACTION_STEP_TYPE_VALUES = frozenset(get_args(MarketActionStepType))


class MarketActionDraftSchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketActionDraftRequest(MarketActionDraftSchemaBase):
    target_processor_ids: list[UUID] | None = None
    include_optional_review_steps: bool = True


class MarketActionDraftProductRef(MarketActionDraftSchemaBase):
    product_id: str
    slug: str
    name: str
    provider_name: str


class MarketActionDraftAIInstanceRef(MarketActionDraftSchemaBase):
    ai_instance_id: UUID
    name: str


class MarketActionStep(MarketActionDraftSchemaBase):
    step_id: str
    step_type: MarketActionStepType
    title: str
    description: str
    required: bool
    blocking: bool
    depends_on: list[str] = Field(default_factory=list)
    auto_apply_candidate: bool
    payload: dict[str, Any] = Field(default_factory=dict)


class MarketActionDraft(MarketActionDraftSchemaBase):
    draft_state: MarketActionDraftState
    product: MarketActionDraftProductRef
    ai_instance: MarketActionDraftAIInstanceRef
    user_readiness_state: MarketReadinessOverallState
    ai_binding_state: MarketAIInstanceBindingState
    conservative_acquisition_hint: MarketConservativeAcquisitionHint
    blocking_reasons: list[str] = Field(default_factory=list)
    steps: list[MarketActionStep] = Field(default_factory=list)


class MarketActionDraftResponse(MarketActionDraftSchemaBase):
    draft: MarketActionDraft
