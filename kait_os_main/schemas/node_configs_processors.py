"""Processor config schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kait_os_main.core.config import Config


class ChainStepConfig(BaseModel):
    """Chain의 각 단계 설정."""

    tool: str = Field(..., min_length=1)
    args: dict[str, Any] | None = Field(default_factory=dict)
    tool_args: dict[str, Any] | None = None
    output_mapping: dict[str, str] | None = None
    loop: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def normalize_args(self):
        if self.tool_args:
            self.args = self.tool_args
        if self.args is None:
            self.args = {}
        return self


class ChainProcessorConfig(BaseModel):
    """Chain Processor 설정 스키마."""

    chain: list[ChainStepConfig] = Field(..., min_length=1)
    stop_on_error: bool = True
    parallel_steps: list[int] = Field(default_factory=list)
    output_format: Literal["detailed", "compact", "summary"] = "detailed"
    timeout_per_step: int | str = 30

    model_config = ConfigDict(extra="allow")


class UtcpProcessorConfig(BaseModel):
    """UTCP Processor 설정 스키마."""

    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    url: str | None = None
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    headers: dict[str, Any] = Field(default_factory=dict)
    body: dict[str, Any] | str | None = None
    body_template: dict[str, Any] | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    api_key_env: str | None = None
    auth_type: str = "Bearer"
    error_handling: Literal["raise", "return_error", "retry"] = "raise"
    max_retries: int | str = 3
    timeout: int | str = 30

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_mode(self):
        if not self.tool_name and not self.url:
            raise ValueError("UTCP Processor requires either 'tool_name' (Tool Mode) or 'url' (HTTP Mode).")
        return self


class LlmProcessorConfig(BaseModel):
    """LLM Processor 실행 설정 스키마."""

    model: str
    provider: str | None = None
    temperature: float | str | None = None
    max_tokens: int | str | None = None
    top_p: float | str | None = None
    system_prompt: str | None = None
    user_prompt: str | None = None
    input_template: str | None = None
    tools: list[str] = Field(default_factory=list)
    enable_tool_recursion: bool = False
    max_iterations: int | str = 200
    tool_choice: Literal["auto", "required", "none"] = "auto"
    control_mode: Literal["auto", "manual"] = "auto"
    thinking_budget_tokens: int | str | None = None
    input_token_limit: int | str | None = None
    max_input_tokens: int | str | None = None
    context_window: int | str | None = None
    api_key: str | None = None
    base_url: str | None = None
    reasoning: bool | dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def normalize_aliases(self):
        if self.input_template and not self.user_prompt:
            self.user_prompt = self.input_template
        return self


__all__ = [
    "ChainStepConfig",
    "ChainProcessorConfig",
    "UtcpProcessorConfig",
    "LlmProcessorConfig",
]
