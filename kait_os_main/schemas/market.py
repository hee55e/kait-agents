"""Typed public response contracts for the read-only market catalog API."""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

MarketProductKind = Literal[
    "api",
    "tool",
    "connector",
    "viewport",
    "node",
    "direct",
    "context_filter",
    "template",
    "workflow",
]
MarketProductStatus = Literal["draft", "listed", "deprecated", "archived"]
MarketVisibility = Literal["public", "unlisted", "private"]
MarketVerificationTier = Literal["catalog_only", "price_verified", "connector_ready", "tool_ready", "kait_verified"]
MarketPricingStatus = Literal["unknown", "unverified", "verified"]
MarketBillingModel = Literal["free", "usage_based", "subscription", "hybrid", "custom"]
MarketMediaTrustLevel = Literal["local_trusted_asset", "official_remote_asset", "external_reference_only"]

MARKET_PRODUCT_KIND_VALUES = frozenset(get_args(MarketProductKind))
MARKET_PRODUCT_STATUS_VALUES = frozenset(get_args(MarketProductStatus))
MARKET_VISIBILITY_VALUES = frozenset(get_args(MarketVisibility))
MARKET_VERIFICATION_TIER_VALUES = frozenset(get_args(MarketVerificationTier))
MARKET_PRICING_STATUS_VALUES = frozenset(get_args(MarketPricingStatus))


class MarketSchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketDisplayInfo(MarketSchemaBase):
    name: str
    short_description: str
    description: str
    tags: list[str] = Field(default_factory=list)


class MarketProviderInfo(MarketSchemaBase):
    provider_id: str
    name: str
    website_url: str | None = None
    docs_url: str | None = None
    pricing_url: str | None = None


class MarketImageMedia(MarketSchemaBase):
    media_type: Literal["image"]
    url: str
    alt: str
    width: int | None = None
    height: int | None = None
    source_url: str
    trust_level: MarketMediaTrustLevel


class MarketVideoMedia(MarketSchemaBase):
    media_type: Literal["video"]
    title: str
    url: str | None = None
    external_page_url: str | None = None
    poster_url: str | None = None
    captions_url: str | None = None
    width: int | None = None
    height: int | None = None
    source_url: str
    trust_level: MarketMediaTrustLevel


class MarketProductMediaSummary(MarketSchemaBase):
    logo: MarketImageMedia | None = None
    hero_image: MarketImageMedia | None = None
    has_demo_video: bool = False


class MarketProductMedia(MarketSchemaBase):
    logo: MarketImageMedia | None = None
    hero_image: MarketImageMedia | None = None
    demo_video: MarketVideoMedia | None = None


class MarketPublicClassification(MarketSchemaBase):
    categories: list[str] = Field(default_factory=list)
    capability_tags: list[str] = Field(default_factory=list)


class MarketPricingMetering(MarketSchemaBase):
    name: str
    unit: str
    notes: str


class MarketPricingInfo(MarketSchemaBase):
    pricing_status: MarketPricingStatus
    billing_model: MarketBillingModel
    currency: str | None = None
    display_summary: str
    metering: list[MarketPricingMetering] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    last_checked_at: str


class MarketEnvVarInfo(MarketSchemaBase):
    name: str
    required: bool
    secret: bool
    description: str


class MarketInstallAdapterHint(MarketSchemaBase):
    integration_mode: str
    adapter_key: str
    notes: str


class MarketIntegrationInfo(MarketSchemaBase):
    auth_methods: list[str] = Field(default_factory=list)
    connector_supported: bool
    connector_refs: list[str] = Field(default_factory=list)
    prebuilt_tool_supported: bool
    prebuilt_tool_refs: list[str] = Field(default_factory=list)
    env_vars: list[MarketEnvVarInfo] = Field(default_factory=list)
    custom_tool_possible: bool
    install_adapter_hint: MarketInstallAdapterHint


class MarketMarketInfo(MarketSchemaBase):
    use_cases: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    compare_fields: list[str] = Field(default_factory=list)


class MarketSourceRef(MarketSchemaBase):
    kind: str
    label: str
    url: str
    last_checked_at: str


class MarketProductSummary(MarketSchemaBase):
    product_id: str
    slug: str
    name: str
    product_kind: MarketProductKind
    status: MarketProductStatus
    visibility: MarketVisibility
    verification_tier: MarketVerificationTier
    provider_name: str
    categories: list[str] = Field(default_factory=list)
    capability_tags: list[str] = Field(default_factory=list)
    pricing_status: MarketPricingStatus
    display_summary: str
    connector_supported: bool
    prebuilt_tool_supported: bool
    media: MarketProductMediaSummary | None = None


class MarketListAppliedFilters(MarketSchemaBase):
    q: str | None = None
    product_kind: MarketProductKind | None = None
    category: str | None = None
    capability_tag: str | None = None
    verification_tier: MarketVerificationTier | None = None
    pricing_status: MarketPricingStatus | None = None
    connector_supported: bool | None = None
    prebuilt_tool_supported: bool | None = None


class MarketProductListResponse(MarketSchemaBase):
    total: int
    limit: int
    offset: int
    items: list[MarketProductSummary] = Field(default_factory=list)
    applied_filters: MarketListAppliedFilters


class MarketProductDetail(MarketSchemaBase):
    schema_version: str
    product_id: str
    slug: str
    product_kind: MarketProductKind
    status: MarketProductStatus
    visibility: MarketVisibility
    verification_tier: MarketVerificationTier
    display: MarketDisplayInfo
    provider: MarketProviderInfo
    classification: MarketPublicClassification
    pricing: MarketPricingInfo
    integration: MarketIntegrationInfo
    market: MarketMarketInfo
    media: MarketProductMedia | None = None
    source_refs: list[MarketSourceRef] = Field(default_factory=list)


class MarketProductDetailResponse(MarketSchemaBase):
    product: MarketProductDetail


class MarketCompareResponse(MarketSchemaBase):
    requested_slugs: list[str] = Field(default_factory=list)
    total: int
    items: list[MarketProductDetail] = Field(default_factory=list)


class MarketProductFacetResponse(MarketSchemaBase):
    product_kinds: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    capability_tags: list[str] = Field(default_factory=list)
    verification_tiers: list[str] = Field(default_factory=list)
    pricing_statuses: list[str] = Field(default_factory=list)
