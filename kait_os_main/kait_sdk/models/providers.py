"""
KAIT SDK Provider Models - LLM provider schemas and configurations
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class ProviderCompatibility(BaseModel):
    """모델/옵션/도구 호환성 메타데이터"""

    status: str | None = None  # verified | unverified | unsupported | unspecified
    verified: bool | None = None
    reason_code: str | None = None
    warning: str | None = None
    warning_i18n_key: str | None = None


class ProviderConfigOption(BaseModel):
    """프로바이더 설정 옵션"""

    key: str
    type: str  # select, boolean, text, password, range, number, nested_config
    label: str
    description: str | None = None
    default: Any | None = None
    required: bool | None = False
    placeholder: str | None = None
    helper: str | None = None
    applies_to_models: list[str] | None = None
    applies_to_capabilities: list[str] | None = None
    applies_to_versions: list[str] | None = None
    applies_to_auth_modes: list[str] | None = None
    # For select type
    options: list[dict[str, Any]] | None = None
    # For range/number type
    min: float | None = None
    max: float | None = None
    step: float | None = None
    # For nested_config type
    nested_options: list["ProviderConfigOption"] | None = None
    compatibility: ProviderCompatibility | None = None


class ProviderNativeTool(BaseModel):
    """프로바이더 네이티브 도구"""

    type: str
    name: str | None = None
    tool_type: str | None = None
    display_name: str
    description: str
    applies_to_models: list[str] | None = None
    applies_to_capabilities: list[str] | None = None
    compatibility: ProviderCompatibility | None = None


class ProviderModelInfo(BaseModel):
    """프로바이더 모델 정보"""

    id: str
    display_name: str
    description: str | None = None
    supports: list[str]  # ["text", "vision", "audio", "video", "tools", "reasoning"]
    context_window: int | None = None
    max_output_tokens: int | None = None
    supports_tools: bool | None = None
    supports_structured_outputs: bool | None = None
    supports_streaming: bool | None = None
    notes: str | None = None


class ProviderAuthMethod(BaseModel):
    """프로바이더 인증 메서드 (OpenClaw 기준 포함)"""

    model_config = ConfigDict(extra="allow")

    id: str
    label: str | None = None
    kind: Literal["oauth", "api_key", "token", "device_code", "custom"]
    connector_id: str | None = None
    env_key: str | None = None
    config_key: str | None = None
    description: str | None = None


class ProviderSchema(BaseModel):
    """프로바이더 스키마"""

    provider: str
    display_name: str
    version: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    supported_models: list[ProviderModelInfo]
    config_options: list[ProviderConfigOption]
    native_tools: list[ProviderNativeTool] = []
    api_endpoint: str | None = None
    auth_type: str | None = None
    auth_methods: list[ProviderAuthMethod] | None = None
    auth_default: str | None = None
    documentation_url: str | None = None
    model_verification: dict[str, Any] | None = None
