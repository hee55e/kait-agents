"""Schemas for connector APIs."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


ConnectorApplicationOwnership = Literal[
    "kait_managed",
    "deployment_managed",
    "user_byo",
    "dynamic_registration",
    "client_metadata_document",
    "provider_cli",
    "workload_identity",
]


class ConnectorAuthMode(BaseModel):
    """One canonical definition-level authentication mode."""

    id: str
    legacy_alias: str
    protocol: str
    flow: str
    provisioning: str
    credential_kind: str
    runtime_scheme: str
    refresh_policy: str
    implementation_status: str
    application_ownership: ConnectorApplicationOwnership
    credential_owner: str | None = None
    surface_owner: str | None = None
    client_type: str | None = None
    pkce: str | None = None
    selectable: bool


class ConnectorAuthCapability(BaseModel):
    """Definition-level authentication capability."""

    primary_mode: str
    supported_modes: list[ConnectorAuthMode] = Field(default_factory=list)


class ConnectorAvailability(BaseModel):
    """Definition lifecycle and selection contract."""

    status: str
    selectable: bool
    reason: str | None = None


class ConnectorReadiness(BaseModel):
    """Shared readiness projection; provider checks remain explicit/not_checked."""

    ready: bool
    stage: str
    checks: dict[str, str] = Field(default_factory=dict)
    next_actions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ConnectorProviderHealth(BaseModel):
    """Last explicit provider probe result; no implicit network probe is claimed."""

    status: str = "not_checked"
    checked_at: str | None = None
    latency_ms: int | None = None
    provider_status_code: int | None = None
    error_category: str | None = None
    message: str | None = None


class ConnectorSummary(BaseModel):
    """Lightweight connector descriptor used in list responses."""

    id: str
    definition_id: str | None = None
    connector_instance_id: str | None = None
    schema_version: int | None = None
    display_name: str
    description: str | None = None
    connector_type: str | None = None
    auth_type: str | None = None
    auth_mode: str | None = None
    selected_auth_mode: str | None = None
    auth_capability: ConnectorAuthCapability | None = None
    availability: ConnectorAvailability | None = None
    available_auth_modes: list[str] = Field(default_factory=list)
    token_env: str | None = None  # Token 타입 커넥터용 환경변수명

    dynamic_client_registration: dict[str, Any] | None = None
    scopes: list[str] = Field(default_factory=list)
    is_ready: bool = True
    is_connected: bool = False
    is_custom: bool = False
    status: str | None = None
    status_message: str | None = None
    expires_at: str | None = None
    icon_url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    readiness: ConnectorReadiness | None = None
    provider_health: ConnectorProviderHealth | None = None
    local_execution: dict[str, Any] | None = None


class ConnectorListResponse(BaseModel):
    """Wrapper for connector listing endpoints."""

    connectors: list[ConnectorSummary]


class ConnectorDetail(ConnectorSummary):
    """Detailed connector payload."""


class ConnectorCreateRequest(BaseModel):
    """Payload for user-defined MCP connectors."""

    display_name: str = Field(..., max_length=100)
    description: str | None = None
    icon_url: str | None = Field(None, max_length=500)
    transport: str = Field("sse", description="Transport type: 'stdio', 'sse', or 'http'")
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    mcp_server_url: str | None = None
    auth_type: str = Field("none", description="Authentication type for user-defined connectors")
    auth_token: str | None = None


class ConnectorUpdateRequest(BaseModel):
    """Metadata update payload for user-defined connectors."""

    display_name: str | None = Field(None, max_length=100)
    description: str | None = None
    icon_url: str | None = Field(None, max_length=500)


class ConnectorCreateResponse(BaseModel):
    """Response returned after creating a user-defined connector."""

    connector_id: str
    definition_id: str
    connector_instance_id: UUID
    display_name: str
    tool_count: int
    created_tools: list[str]
    updated_tools: list[str]


class OAuthStartResponse(BaseModel):
    """Response payload containing the authorization URL for OAuth flows."""

    authorization_url: str
    state: str
    oauth_attempt_id: str


class OAuthAttemptCancelRequest(BaseModel):
    """Exact OAuth attempt cancellation request."""

    oauth_attempt_id: str = Field(..., min_length=1)


class OAuthAttemptCancelResponse(BaseModel):
    """Terminal cancellation receipt for one OAuth attempt."""

    connector_id: str
    oauth_attempt_id: str
    cancelled: bool
    terminal_status: str | None = None


class ConnectorToolSummary(BaseModel):
    """Descriptor for tools discovered via connectors.

    ``name`` remains the provider-native/display name for MCP connectors.
    ``toolName``/``canonicalName``/``utcpName`` expose the canonical UTCP
    UserTool name that can be safely persisted in processor/node allowed_tools.
    """

    name: str | None = None
    toolName: str | None = None
    canonicalName: str | None = None
    utcpName: str | None = None
    description: str | None = None
    registered: bool = False
    input_schema: dict[str, Any] | None = None
    connector_id: str | None = None
    connector_type: str | None = None
    definition_id: str | None = None
    connector_instance_id: str | None = None
    definition_hash: str | None = None
    sync_status: str | None = None
    connector_display_name: str | None = None
    raw: dict[str, Any] | None = None


class ConnectorToolsResponse(BaseModel):
    """Response payload for connector tool listings."""

    connector_id: str
    tools: list[ConnectorToolSummary]


# Connector Profile schemas. These payloads are deliberately secret-free and
# remain separate from ConnectorInstance credential/account lifecycle schemas.
ConnectorProfileTrackingMode = Literal["follow_latest", "pin_revision"]
ConnectorProfileScopeType = Literal["processor", "node"]


class ConnectorProfileCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = None
    entries: dict[str, Any]


class ConnectorProfileMetadataUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = None


class ConnectorProfileRevisionCreateRequest(BaseModel):
    entries: dict[str, Any]


class ConnectorProfileRevisionResponse(BaseModel):
    revision_id: UUID
    profile_id: UUID
    revision_number: int
    schema_version: int
    entries: dict[str, Any]
    content_hash: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConnectorProfileSummaryResponse(BaseModel):
    profile_id: UUID
    name: str
    description: str | None = None
    created_at: datetime
    updated_at: datetime
    latest_revision_id: UUID | None = None
    latest_revision_number: int | None = None
    latest_content_hash: str | None = None


class ConnectorProfileDetailResponse(ConnectorProfileSummaryResponse):
    revisions: list[ConnectorProfileRevisionResponse] = Field(default_factory=list)


class ConnectorProfileListResponse(BaseModel):
    profiles: list[ConnectorProfileSummaryResponse] = Field(default_factory=list)


class ConnectorProfileCreateResponse(BaseModel):
    profile: ConnectorProfileSummaryResponse
    revision: ConnectorProfileRevisionResponse


class ConnectorProfileAssignmentRequest(BaseModel):
    profile_id: UUID
    tracking_mode: ConnectorProfileTrackingMode = "follow_latest"
    pinned_revision_id: UUID | None = None


class ConnectorProfileAssignmentResponse(BaseModel):
    assignment_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    profile_id: UUID
    tracking_mode: ConnectorProfileTrackingMode
    pinned_revision_id: UUID | None = None
    resolved_revision_id: UUID | None = None
    resolved_revision_number: int | None = None
    created_at: datetime
    updated_at: datetime


class ConnectorConnectionBindingRequest(BaseModel):
    connector_instance_id: UUID


class ConnectorConnectionBindingResponse(BaseModel):
    binding_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    connector_id: str
    connector_instance_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConnectorConnectionBindingListResponse(BaseModel):
    bindings: list[ConnectorConnectionBindingResponse] = Field(default_factory=list)


class ConnectorUseSiteOverrideUpsertRequest(BaseModel):
    processor_id: UUID
    scope_type: ConnectorProfileScopeType
    scope_key: str = Field(..., min_length=1, max_length=255)
    connector_id: str = Field(..., min_length=1, max_length=100)
    configs: dict[str, Any]


class ConnectorUseSiteOverrideResponse(BaseModel):
    override_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    processor_id: UUID
    scope_type: ConnectorProfileScopeType
    scope_key: str
    connector_id: str
    configs: dict[str, Any]
    content_hash: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConnectorUseSiteOverrideListResponse(BaseModel):
    overrides: list[ConnectorUseSiteOverrideResponse] = Field(default_factory=list)


class ConnectorProfilePortableMetadata(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = None


class ConnectorProfilePortablePayload(BaseModel):
    schema_version: Literal[1]
    profile: ConnectorProfilePortableMetadata
    entries: dict[str, Any]


class ConnectorProfileEffectivePreviewRequest(BaseModel):
    ai_instance_id: UUID
    processor_id: UUID | None = None
    node_id: str | None = Field(None, min_length=1, max_length=255)
    request_entries: dict[str, Any] | None = None
    connector_ids: list[str] | None = None


class ConnectorProfileEffectivePreviewResponse(BaseModel):
    schema_version: Literal[2]
    resolver: str
    content_hash: str
    ai_instance_id: UUID
    processor_id: UUID | None = None
    node_id: str | None = None
    profile: dict[str, Any] | None = None
    configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    connection_bindings: list[dict[str, Any]] = Field(default_factory=list)
