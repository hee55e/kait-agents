"""Authenticated per-user market readiness overlay schemas."""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.schemas.market import MarketProductKind, MarketVerificationTier

MarketReadinessOverallState = Literal[
    "ready_now",
    "credentials_required",
    "connector_required",
    "prebuilt_tool_required",
    "custom_tool_required",
    "manual_setup_required",
]
MarketCredentialReadinessStatus = Literal["not_required", "ready", "missing_required"]
MarketConnectorReadinessStatus = Literal[
    "not_applicable",
    "connected",
    "available_but_not_connected",
    "missing_from_platform",
    "manual_setup_required",
]
MarketToolReadinessStatus = Literal[
    "not_applicable",
    "prebuilt_tool_available",
    "prebuilt_tool_missing",
    "custom_tool_available",
    "custom_tool_possible",
    "manual_setup_only",
]
MarketConservativeAcquisitionHint = Literal[
    "none",
    "credentials_already_present",
    "external_access_likely_required",
    "pricing_review_recommended",
]

MARKET_READINESS_OVERALL_STATE_VALUES = frozenset(get_args(MarketReadinessOverallState))
MARKET_CREDENTIAL_READINESS_STATUS_VALUES = frozenset(get_args(MarketCredentialReadinessStatus))
MARKET_CONNECTOR_READINESS_STATUS_VALUES = frozenset(get_args(MarketConnectorReadinessStatus))
MARKET_TOOL_READINESS_STATUS_VALUES = frozenset(get_args(MarketToolReadinessStatus))
MARKET_CONSERVATIVE_ACQUISITION_HINT_VALUES = frozenset(get_args(MarketConservativeAcquisitionHint))


class MarketReadinessSchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketReadinessProductRef(MarketReadinessSchemaBase):
    product_id: str
    slug: str
    name: str
    provider_name: str
    product_kind: MarketProductKind
    verification_tier: MarketVerificationTier


class MarketCredentialReadiness(MarketReadinessSchemaBase):
    status: MarketCredentialReadinessStatus
    required_env_vars: list[str] = Field(default_factory=list)
    present_env_vars: list[str] = Field(default_factory=list)
    missing_env_vars: list[str] = Field(default_factory=list)


class MarketConnectorReadiness(MarketReadinessSchemaBase):
    status: MarketConnectorReadinessStatus
    declared_connector_refs: list[str] = Field(default_factory=list)
    available_connector_refs: list[str] = Field(default_factory=list)
    connected_connector_refs: list[str] = Field(default_factory=list)
    missing_platform_connector_refs: list[str] = Field(default_factory=list)
    disconnected_connector_refs: list[str] = Field(default_factory=list)


class MarketToolReadiness(MarketReadinessSchemaBase):
    status: MarketToolReadinessStatus
    declared_prebuilt_tool_refs: list[str] = Field(default_factory=list)
    available_prebuilt_tool_refs: list[str] = Field(default_factory=list)
    missing_prebuilt_tool_refs: list[str] = Field(default_factory=list)
    generated_custom_tool_name: str | None = None
    generated_custom_tool_exists: bool = False
    supported_custom_tool_adapter_key: str | None = None
    custom_tool_apply_supported: bool = False
    custom_tool_possible: bool
    manual_setup_only: bool


class MarketProductReadiness(MarketReadinessSchemaBase):
    product: MarketReadinessProductRef
    overall_state: MarketReadinessOverallState
    credential_readiness: MarketCredentialReadiness
    connector_readiness: MarketConnectorReadiness
    tool_readiness: MarketToolReadiness
    conservative_acquisition_hint: MarketConservativeAcquisitionHint
    recommended_next_steps: list[str] = Field(default_factory=list)


class MarketProductReadinessResponse(MarketReadinessSchemaBase):
    readiness: MarketProductReadiness


class MarketBulkReadinessRequest(MarketReadinessSchemaBase):
    slugs: list[str] = Field(default_factory=list)


class MarketBulkReadinessItem(MarketProductReadiness):
    pass


class MarketBulkReadinessResponse(MarketReadinessSchemaBase):
    requested_slugs: list[str] = Field(default_factory=list)
    total: int
    items: list[MarketBulkReadinessItem] = Field(default_factory=list)
