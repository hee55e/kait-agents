"""JSONB validation models: processor/perception related schemas."""

from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _zero_to_none(value: Any) -> Any:
    """Treat UI sentinel 0 as provider/runtime default for token caps."""
    if value == 0 and not isinstance(value, bool):
        return None
    return value

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.schemas.provider_oauth_profile import (
    OAUTH_SELECTION_MODEL_MAX_LENGTH,
    OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH,
    validate_sticky_oauth_profile_ring,
)
from kait_os_main.schemas.tool_fold import ToolExposurePolicy as ToolExposurePolicyConfig


class LLMProviderConfig(BaseModel):
    """LLM 프로바이더 설정"""

    provider: str = Field(..., description="Provider identifier (e.g. openai, custom, dashscope)")
    model: str
    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(None, gt=0)
    top_p: float | None = Field(None, ge=0.0, le=1.0)
    thinking_budget_tokens: int | None = Field(None, gt=0)

    @field_validator("max_tokens", mode="before")
    @classmethod
    def normalize_zero_token_cap(cls, value: Any) -> Any:
        return _zero_to_none(value)

    @field_validator("temperature")
    @classmethod
    def validate_temperature(cls, value):
        if value is not None and (value < 0 or value > 2):
            raise ValueError("temperature must be between 0 and 2")
        return value


class ResponseSegmentsConfig(BaseModel):
    """응답 세그먼트 캡처 설정"""

    thinking: bool = True
    content: bool = True
    tool: bool = True
    tool_output: bool = True
    api_response: bool = True
    script_result: bool = True
    # Legacy/manifest alias accepted on input only. Canonical key is `tool`.
    tool_calls: bool | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def normalize_aliases(self) -> "ResponseSegmentsConfig":
        if self.tool_calls is not None:
            self.tool = bool(self.tool_calls)
        return self


class ContextVisibilityConfig(BaseModel):
    """컨텍스트 가시성 설정"""

    show_user_prompt: bool = True
    show_processor_outputs: bool = False
    pipeline_history_config: dict[str, Any] | None = None
    response_segments: ResponseSegmentsConfig | None = None


class TokenBudgetConfig(BaseModel):
    """토큰 예산 관리"""

    max_input_tokens: int | None = Field(None, gt=0)
    max_output_tokens: int | None = Field(None, gt=0)
    trim_strategy: Literal["oldest_first", "summary", "smart"] = "oldest_first"


class ProcessorConfigBase(BaseModel):
    """ProcessorUnit.config 기본 스키마"""

    schema_version: str = "1.0"
    share_context: bool = False
    streaming_enabled: bool = True
    error_handling: Literal["continue", "stop", "retry"] = "stop"
    retry_count: int = Field(3, ge=0, le=10)
    timeout_seconds: float | None = Field(None, gt=0)
    context_visibility: ContextVisibilityConfig | None = None
    token_budget: TokenBudgetConfig | None = None
    # Owner tool lifecycle hooks (core/agents/processor_hooks.py). Validated at
    # save so a malformed block is refused here instead of vetoing every tool
    # call of the processor at runtime.
    hooks: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("hooks", mode="before")
    @classmethod
    def validate_hooks(cls, value: Any) -> Any:
        if value in (None, {}):
            return None
        from kait_os_main.core.agents.contracts import normalize_agent_hooks

        normalize_agent_hooks(value)
        return value


class LLMProcessorConfig(ProcessorConfigBase):
    """LLM 프로세서 전용 설정"""

    provider: str = Field(..., description="Provider identifier (e.g. openai, custom, anthropic)")
    model: str
    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(None, gt=0)
    top_p: float | None = Field(None, ge=0.0, le=1.0)
    thinking_budget_tokens: int | None = Field(None, gt=0)
    input_token_limit: int | None = Field(None, gt=0)
    max_input_tokens: int | None = Field(None, gt=0)
    context_window: int | None = Field(None, gt=0)
    max_tool_iterations: int = Field(200, ge=0, le=10000)
    tool_choice: Literal["auto", "required", "none"] = "auto"
    control_mode: Literal["auto", "manual"] = "auto"

    tool_exposure_policy: ToolExposurePolicyConfig | None = None

    @field_validator("max_tokens", mode="before")
    @classmethod
    def normalize_zero_token_cap(cls, value: Any) -> Any:
        return _zero_to_none(value)

    @model_validator(mode="after")
    def validate_oauth_selection_identity_lengths(self) -> "LLMProcessorConfig":
        extras = self.model_extra or {}
        raw_policy = extras.get("oauth_account_policy")
        if raw_policy is not None and not isinstance(raw_policy, dict):
            raise ValueError("oauth_account_policy must be an object")
        if isinstance(raw_policy, dict):
            policy_key = str(raw_policy.get("policy_key") or raw_policy.get("id") or "").strip()
            if len(policy_key) > OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH:
                raise ValueError(
                    "oauth_account_policy.policy_key/id must be at most "
                    f"{OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH} characters"
                )
            strategy = str(raw_policy.get("strategy") or "fixed").strip().lower()
            if strategy == "sticky_failover":
                profile_ids = [
                    str(item.get("profile_id"))
                    for item in (raw_policy.get("profiles") or [])
                    if isinstance(item, dict) and item.get("profile_id")
                ]
                validate_sticky_oauth_profile_ring(
                    profile_ids,
                    raw_policy.get("anchor_profile_id"),
                )

        auth_mode = str(extras.get("auth_mode") or "").strip().lower()
        oauth_selection_configured = (
            raw_policy is not None
            or bool(extras.get("oauth_profile_id"))
            or auth_mode in {"oauth", "device_code"}
        )
        if oauth_selection_configured and len(self.model) > OAUTH_SELECTION_MODEL_MAX_LENGTH:
            raise ValueError(
                "OAuth account selection model must be at most "
                f"{OAUTH_SELECTION_MODEL_MAX_LENGTH} characters"
            )
        return self


class ToolProcessorConfig(ProcessorConfigBase):
    """Tool 프로세서 전용 설정"""

    tool_name: str
    tool_args: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool_name")
    @classmethod
    def validate_tool_name(cls, value):
        if not value or not isinstance(value, str):
            raise ValueError("tool_name must be a non-empty string")
        return value


class APIProcessorConfig(ProcessorConfigBase):
    """API 프로세서 전용 설정"""

    url: str
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    auth_type: Literal["bearer", "basic", "api_key"] | None = None
    retry_on_failure: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if not value.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        return value


ProcessorConfig = Union[
    LLMProcessorConfig,
    ToolProcessorConfig,
    APIProcessorConfig,
    ProcessorConfigBase,
]


class PerceptionConfigSchema(BaseModel):
    """ProcessorUnit.perception_config 스키마"""

    schema_version: str = "1.0"
    perception_pipeline_enabled: bool = True
    filter_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)

    model_config = ConfigDict(extra="allow")


__all__ = [
    "LLMProviderConfig",
    "ResponseSegmentsConfig",
    "ContextVisibilityConfig",
    "TokenBudgetConfig",
    "ProcessorConfigBase",
    "LLMProcessorConfig",
    "ToolProcessorConfig",
    "APIProcessorConfig",
    "ProcessorConfig",
    "PerceptionConfigSchema",
    "ProcessorType",
]
