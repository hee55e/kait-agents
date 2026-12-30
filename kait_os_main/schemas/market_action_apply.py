"""Authenticated market action-apply schemas."""

from __future__ import annotations

from typing import Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.schemas.market_ai_instance_readiness import MarketAIInstanceBindingState
from kait_os_main.schemas.market_readiness import MarketReadinessOverallState

MarketActionApplyStatus = Literal["success", "partial", "failed"]
MarketActionApplyStepStatus = Literal["applied", "skipped", "failed", "not_supported"]

MARKET_ACTION_APPLY_STATUS_VALUES = frozenset(get_args(MarketActionApplyStatus))
MARKET_ACTION_APPLY_STEP_STATUS_VALUES = frozenset(get_args(MarketActionApplyStepStatus))


class MarketActionApplySchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketActionApplyRequest(MarketActionApplySchemaBase):
    step_ids: list[str] = Field(default_factory=list)
    env_values: dict[str, str] | None = None
    target_processor_id: UUID | None = None
    allow_partial_apply: bool = False


class MarketActionApplyProductRef(MarketActionApplySchemaBase):
    product_id: str
    slug: str
    name: str
    provider_name: str


class MarketActionApplyAIInstanceRef(MarketActionApplySchemaBase):
    ai_instance_id: UUID
    name: str


class MarketActionApplyStepResult(MarketActionApplySchemaBase):
    step_id: str
    step_type: str
    status: MarketActionApplyStepStatus
    reason_code: str | None = None
    message: str
    affected_env_var_names: list[str] = Field(default_factory=list)
    affected_tool_refs: list[str] = Field(default_factory=list)
    affected_user_tool_id: UUID | None = None
    tool_provisioning_action: str | None = None
    target_processor_id: UUID | None = None
    target_processor_name: str | None = None


class MarketActionApplyResponse(MarketActionApplySchemaBase):
    product: MarketActionApplyProductRef
    ai_instance: MarketActionApplyAIInstanceRef
    apply_status: MarketActionApplyStatus
    requested_step_ids: list[str] = Field(default_factory=list)
    step_results: list[MarketActionApplyStepResult] = Field(default_factory=list)
    post_apply_user_readiness_state: MarketReadinessOverallState | None = None
    post_apply_ai_binding_state: MarketAIInstanceBindingState | None = None
