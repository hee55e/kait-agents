"""
Processor configuration models.

설정(validation) 책임만 담당합니다.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kait_os_main.core.common.enums import ErrorHandling, ProcessorType
from kait_os_main.core.skills.contracts import ProcessorSkillProfile
from kait_os_main.schemas.tool_fold import ToolExposurePolicy as ToolExposurePolicyConfig


class BaseProcessorConfig(BaseModel):
    """
    모든 프로세서 설정의 기본 클래스.

    공통 필드:
    - processor_type: 프로세서 타입 식별자
    - error_handling: 에러 발생 시 처리 전략
    - timeout: 실행 타임아웃 (초, 0=무제한)
    - max_retries: 최대 재시도 횟수
    """

    processor_type: ProcessorType | None = None
    error_handling: ErrorHandling = ErrorHandling.RETURN_ERROR
    timeout: int | None = Field(default=None, ge=0)
    max_retries: int = Field(default=0, ge=0, le=10)
    # Skill binding profile: artifact storage owner remains explicit user_id;
    # processor config owns only activation/catalog exposure for this execution unit.
    skills: ProcessorSkillProfile = Field(default_factory=ProcessorSkillProfile)

    model_config = ConfigDict(
        use_enum_values=True,
        extra="allow",  # 하위 호환성을 위해 추가 필드 허용
    )


class LLMProviderConfig(BaseModel):
    """
    LLM Provider 설정 (nested config).

    프론트엔드에서 llm_provider 필드로 전달되는 설정.
    """

    provider: str | None = None
    model: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None

    # Token limits
    max_tokens: int | None = Field(default=None, ge=1)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    context_window: int | None = Field(default=None, ge=1)
    input_token_limit: int | None = Field(default=None, ge=1)
    prompt_token_limit: int | None = Field(default=None, ge=1)

    # Generation parameters
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=1)
    frequency_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)
    presence_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)

    model_config = ConfigDict(extra="allow")


class LLMProcessorConfig(BaseProcessorConfig):
    """
    LLM 프로세서 설정.

    필수: model (또는 llm_provider.model)
    """

    # Provider 설정 (root level 또는 nested)
    provider: str | None = None
    model: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None

    # Nested provider config (프론트엔드 호환)
    llm_provider: LLMProviderConfig | None = None

    # Token limits
    max_tokens: int | None = Field(default=None, ge=1)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    context_window: int | None = Field(default=None, ge=1)
    input_token_limit: int | None = Field(default=None, ge=1)

    # Generation parameters
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=1)
    frequency_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)
    presence_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)

    # System prompt
    system_prompt: str | None = None

    # Tool configuration
    tools: list[str] | None = None
    allowed_tools: list[str] | None = None  # Legacy alias (prefer tools)
    enable_tool_recursion: bool = True  # 도구 바인딩 시 재귀가 일반적
    max_iterations: int = Field(default=200, ge=0)  # 0 = historical unlimited sentinel

    tool_exposure_policy: ToolExposurePolicyConfig | None = None

    # Reasoning/Thinking
    reasoning: bool | None = None
    show_reasoning: bool | None = None

    # Response format
    response_format: dict[str, Any] | None = None
    structured_output: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_model_present(self) -> LLMProcessorConfig:
        """model이 root level 또는 llm_provider에 있어야 함"""
        root_model = self.model
        nested_model = self.llm_provider.model if self.llm_provider else None

        if not root_model and not nested_model:
            # 경고만 (기존 코드와의 호환성)
            pass

        return self

    @model_validator(mode="after")
    def normalize_tool_fields(self) -> LLMProcessorConfig:
        """Legacy allowed_tools를 tools로 정규화."""
        if self.allowed_tools and not self.tools:
            self.tools = list(self.allowed_tools)
        if self.allowed_tools is not None:
            self.allowed_tools = None
        return self

    def get_effective_model(self) -> str | None:
        """실제 사용할 모델명 반환 (우선순위: root > nested)"""
        if self.model:
            return self.model
        if self.llm_provider and self.llm_provider.model:
            return self.llm_provider.model
        return None

    def get_effective_provider(self) -> str | None:
        """실제 사용할 provider명 반환"""
        if self.provider:
            return self.provider
        if self.llm_provider and self.llm_provider.provider:
            return self.llm_provider.provider
        return None


class UTCPProcessorConfig(BaseProcessorConfig):
    """
    UTCP 프로세서 설정.

    두 가지 모드:
    1. UTCP 도구 모드: tool_name 지정
    2. Ad-hoc HTTP 모드: url, method 지정
    """

    # UTCP 도구 모드
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None

    # Ad-hoc HTTP 모드
    url: str | None = None
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH"] = "POST"
    headers: dict[str, str] | None = None
    body: dict[str, Any] | None = None
    body_template: str | None = None
    params: dict[str, str] | None = None
    api_key_env: str | None = None
    auth_type: Literal["bearer", "basic", "api_key", "none"] | None = None

    # Response handling
    response_path: str | None = None  # JSONPath for extracting response
    response_transform: str | None = None  # Python expression for transform

    @model_validator(mode="after")
    def validate_mode(self) -> UTCPProcessorConfig:
        """tool_name 또는 url 중 하나는 필수"""
        if not self.tool_name and not self.url:
            # 경고만 (런타임에 검증)
            pass
        return self


class ChainProcessorConfig(BaseProcessorConfig):
    """
    체인 프로세서 설정.

    여러 프로세서를 순차적으로 실행합니다.
    """

    # 체인 구성
    steps: list[str] = Field(default_factory=list)  # processor_id 리스트
    step_configs: dict[str, dict[str, Any]] | None = None  # step별 설정 오버라이드

    # 실행 제어
    stop_on_error: bool = True
    pass_through_input: bool = False  # True면 원본 입력을 각 step에 전달
