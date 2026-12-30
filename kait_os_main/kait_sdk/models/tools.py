"""
KAIT SDK Tools Models - User tools (UTCP), MCP connectors, and tool execution
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    validate_tool_output_type,
)

# ===== User Tools (UTCP) =====


class UserToolBase(BaseModel):
    """도구 기본 스키마"""

    name: str = Field(..., description="도구 이름 (영문, 언더스코어만)")
    display_name: str | None = Field(None, description="UI 표시용 이름")
    description: str | None = Field(None, description="도구 설명")
    category: str | None = Field("custom", description="도구 카테고리")
    icon_url: str | None = Field(None, description="도구 아이콘 URL")
    definition: dict[str, Any] = Field(..., description="UTCP 도구 정의")
    tags: list[str] | None = Field(default_factory=list, description="태그 리스트")
    output_type: str | None = Field(
        default=DEFAULT_TOOL_OUTPUT_TYPE,
        description="도구 출력 타입 (UTCP metadata.output_type과 동일 계약)",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """도구 이름 검증"""
        import re

        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_\\-]*$", v):
            raise ValueError(
                "Tool name must start with letter and contain only letters, numbers, underscores, and hyphens"
            )
        if len(v) > 100:
            raise ValueError("Tool name must be less than 100 characters")
        return v

    @field_validator("output_type")
    @classmethod
    def validate_output_type(cls, v: str | None) -> str:
        """출력 타입 검증 (SSOT 계약 + 레거시 alias 정규화)."""
        if v is None:
            return DEFAULT_TOOL_OUTPUT_TYPE
        return validate_tool_output_type(v, allow_unknown=False, fallback=DEFAULT_TOOL_OUTPUT_TYPE)

    @field_validator("definition")
    @classmethod
    def validate_definition(cls, v: dict[str, Any]) -> dict[str, Any]:
        """UTCP 정의 검증"""
        if "description" not in v:
            raise ValueError("Tool definition must have 'description'")
        if "tool_provider" not in v:
            raise ValueError("Tool definition must have 'tool_provider'")

        provider = v["tool_provider"]
        if "provider_type" not in provider:
            raise ValueError("tool_provider must have 'provider_type'")

        provider_type = provider["provider_type"]
        allowed_types = [
            "http",
            "https",
            "websocket",
            "ws",
            "wss",
            "sse",
            "http_stream",
            "grpc",
            "graphql",
            "cli",
            "tcp",
            "udp",
            "webrtc",
            "computer_use",
            "gemini_computer_use",
            "subagent",
            "mcp",
            "llm",
            "native",
        ]
        if provider_type not in allowed_types:
            raise ValueError(f"Invalid provider_type: {provider_type}. Allowed: {', '.join(allowed_types)}")

        if provider_type == "http":
            if "url_template" not in provider:
                raise ValueError("HTTP provider must have 'url_template'")
            if "http_method" not in provider:
                provider["http_method"] = "POST"

        return v


class UserToolCreate(UserToolBase):
    """사용자 도구 생성 요청"""

    pass


class UserToolUpdate(BaseModel):
    """사용자 도구 수정 요청"""

    display_name: str | None = None
    description: str | None = None
    category: str | None = None
    icon_url: str | None = None
    definition: dict[str, Any] | None = None
    tags: list[str] | None = None
    is_active: bool | None = None
    output_type: str | None = None


class UserTool(UserToolBase):
    """사용자 도구 응답 스키마"""

    tool_id: UUID
    user_id: UUID
    is_active: bool = Field(default=True)
    usage_count: int = Field(default=0)
    created_at: datetime
    updated_at: datetime
    icon_url: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
    )

    @field_serializer("tool_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class UserToolList(BaseModel):
    """도구 목록 응답"""

    tools: list[UserTool]
    total: int


class UserToolValidation(BaseModel):
    """도구 검증 요청/응답"""

    definition: dict[str, Any]
    is_valid: bool | None = None
    errors: list[str] | None = None
    warnings: list[str] | None = None


class UserToolTest(BaseModel):
    """도구 테스트 요청"""

    tool_id: UUID | None = None
    definition: dict[str, Any] | None = None
    test_inputs: dict[str, Any]
    client_secrets: dict[str, str] | None = Field(None, description="테스트용 API 키/토큰")


class UserToolTestResult(BaseModel):
    """도구 테스트 결과"""

    success: bool
    result: Any | None = None
    error: str | None = None
    execution_time_ms: float | None = None


# ===== Connector Models =====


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
    """Canonical connector authentication mode descriptor."""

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
    """Definition-level connector authentication capability."""

    primary_mode: str
    supported_modes: list[ConnectorAuthMode] = Field(default_factory=list)


class ConnectorAvailability(BaseModel):
    """Definition lifecycle and selection contract."""

    status: str
    selectable: bool
    reason: str | None = None


class ConnectorReadiness(BaseModel):
    """Structured connector readiness projection."""

    ready: bool
    stage: str
    checks: dict[str, str] = Field(default_factory=dict)
    next_actions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ConnectorProviderHealth(BaseModel):
    """Last explicit provider-health observation."""

    status: str = "not_checked"
    checked_at: str | None = None
    latency_ms: int | None = None
    provider_status_code: int | None = None
    error_category: str | None = None
    message: str | None = None


class ConnectorSummary(BaseModel):
    """커넥터 요약 정보"""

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
    token_env: str | None = None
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


class ConnectorListResponse(BaseModel):
    """커넥터 목록 응답"""

    connectors: list[ConnectorSummary]


class ConnectorDetail(ConnectorSummary):
    """커넥터 상세 정보"""


class ConnectorCreateRequest(BaseModel):
    """커넥터 생성 요청 (사용자 정의 MCP 커넥터)"""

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
    """커넥터 메타데이터 업데이트 요청"""

    display_name: str | None = Field(None, max_length=100)
    description: str | None = None
    icon_url: str | None = Field(None, max_length=500)


class ConnectorCreateResponse(BaseModel):
    """커넥터 생성 응답"""

    connector_id: str
    definition_id: str
    connector_instance_id: UUID
    display_name: str
    tool_count: int
    created_tools: list[str]
    updated_tools: list[str]


class OAuthStartResponse(BaseModel):
    """OAuth 인증 시작 응답"""

    authorization_url: str
    state: str


class ConnectorToolSummary(BaseModel):
    """커넥터에서 발견된 도구 요약"""

    name: str | None = None
    description: str | None = None
    registered: bool = False
    input_schema: dict[str, Any] | None = None
    connector_id: str | None = None
    connector_type: str | None = None
    connector_display_name: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class ConnectorToolsResponse(BaseModel):
    """커넥터 도구 목록 응답"""

    connector_id: str
    tools: list[ConnectorToolSummary]


# ===== MCP Models =====


class MCPTestRequest(BaseModel):
    """MCP 연결 테스트 요청"""

    provider: dict[str, Any] = Field(..., description="MCP provider configuration")
    http_method: str = Field("POST", description="HTTP method to use for the test request (GET or POST)")
    payload: dict[str, Any] | None = Field(None, description="Optional JSON payload for POST requests")
    headers: dict[str, str] | None = Field(None, description="Optional HTTP headers for the request")


class MCPServerConfig(BaseModel):
    """MCP 서버 설정"""

    name: str
    transport: str | None = "sse"
    command: str | None = None
    args: list[str] | None = None
    url: str | None = None
    description: str | None = None
    env: dict[str, str] | None = None
    auth_type: str | None = "none"
    auth_token: str | None = None
    icon_url: str | None = None
    headers: dict[str, str] | None = None
    query_params: dict[str, str] | None = None


class MCPToolExecuteRequest(BaseModel):
    """MCP 도구 실행 요청"""

    serverId: str
    toolName: str
    parameters: dict[str, Any] | None = None


# ===== Tool System Models =====


class ToolMetadata(BaseModel):
    """도구 메타데이터"""

    name: str
    description: str
    category: str | None = None
    is_loaded: bool


class ToolListResponse(BaseModel):
    """도구 목록 응답"""

    total: int
    tools: list[ToolMetadata]
    mode: str  # "lazy" or "eager"


class ToolPreloadResponse(BaseModel):
    """도구 사전 로드 응답"""

    success: bool
    message: str
    tool: dict[str, Any] | None = None


class ToolCreateRequest(BaseModel):
    """도구 생성 요청"""

    category: str
    name: str
    definition: dict[str, Any]


class ToolUpdateRequest(BaseModel):
    """도구 업데이트 요청"""

    definition: dict[str, Any]
