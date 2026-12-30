"""
Executor Configuration - Pydantic 기반 통합 설정

이 모듈은 ExecutorConfig를 Pydantic 모델로 재정의하여
타입 안전성과 검증을 제공합니다.

기존 dataclass 기반 ExecutorConfig와 하위 호환됩니다.

우선순위: runtime_override > user_db > environment > system_default
"""

from __future__ import annotations

import logging
import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# 새 설정 시스템에서 기본값 가져오기
from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.env_flags import is_truthy_env_value

logger = logging.getLogger(__name__)

# ============================================================================
# Helper Functions
# ============================================================================

def _parse_int(value: str, default: int) -> int:
    """환경변수 문자열을 int로 안전하게 파싱"""
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _get_env_int(key: str, default: int) -> int:
    """환경변수에서 int 값 가져오기"""
    value = os.getenv(key)
    return _parse_int(value, default) if value else default


def _get_env_optional_positive_int(key: str, default: int | None = None) -> int | None:
    """환경변수에서 optional positive int 값 가져오기"""
    value = os.getenv(key)
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (ValueError, TypeError):
        return default
    return parsed if parsed > 0 else None


def _get_env_bool(key: str, default: bool) -> bool:
    """환경변수에서 bool 값 가져오기"""
    return is_truthy_env_value(os.getenv(key), default=str(default).lower())


# ============================================================================
# ExecutorConfig Pydantic Model
# ============================================================================


class ExecutorConfig(BaseModel):
    """
    실행기 설정 (Pydantic 모델).

    RuntimeExecutorConfig의 값을 기본값으로 사용하면서
    환경변수와 사용자 설정으로 오버라이드 가능합니다.

    Attributes:
        MAX_ITERATIONS: 도구 재귀 호출 최대 횟수 (0=무제한)
        MAX_RECURSIVE_ITERATIONS: 재귀 실행 최대 횟수 (0=무제한)
        MAX_SELF_INVOKES: 자기 호출 최대 횟수
        ... (기타 설정 필드들)
    """

    # Iteration limits
    MAX_ITERATIONS: int = Field(
        default_factory=lambda: RuntimeExecutorConfig.MAX_ITERATIONS,
        ge=0,
        description="도구 재귀 호출 최대 횟수 (0=무제한)",
    )
    MAX_RECURSIVE_ITERATIONS: int = Field(
        default_factory=lambda: RuntimeExecutorConfig.MAX_RECURSIVE_ITERATIONS,
        ge=0,
        description="재귀 실행 최대 횟수 (0=무제한)",
    )
    MAX_SELF_INVOKES: int = Field(default=100, ge=0, description="자기 호출 최대 횟수")

    # Message limits
    MAX_MESSAGE_PREVIEW_LENGTH: int = Field(default=200, ge=0)
    MAX_LOG_SUMMARY_LENGTH: int = Field(default_factory=lambda: RuntimeExecutorConfig.MAX_LOG_SUMMARY_LENGTH, ge=0)
    MAX_TOOL_RESULT_LENGTH: int = Field(default_factory=lambda: RuntimeExecutorConfig.MAX_TOOL_RESULT_LENGTH, ge=0)
    MAX_PARALLEL_TOOL_BATCH_SIZE: int = Field(
        default_factory=lambda: RuntimeExecutorConfig.MAX_PARALLEL_TOOL_BATCH_SIZE,
        ge=1,
        description="safe tool batch 최대 동시 실행 수",
    )

    # Timeouts (seconds)
    TOOL_EXECUTION_TIMEOUT: int = Field(
        default_factory=lambda: RuntimeExecutorConfig.TOOL_TIMEOUT,
        ge=0,
        description="도구 실행 타임아웃 (초, 0=무제한)",
    )
    LLM_REQUEST_TIMEOUT: int = Field(
        default_factory=lambda: RuntimeExecutorConfig.LLM_TIMEOUT,
        ge=0,
        description="LLM 요청 타임아웃 (초, 0=무제한)",
    )
    LLM_STREAM_FIRST_CHUNK_TIMEOUT: int | None = Field(
        default_factory=lambda: RuntimeExecutorConfig.LLM_STREAM_FIRST_CHUNK_TIMEOUT,
        ge=1,
        le=3600,
        description="스트리밍 LLM 첫 청크 대기 타임아웃 (초, None=비활성)",
    )

    # Debug flags
    DEBUG_MESSAGES: bool = Field(default=False)
    DEBUG_TOOL_CALLS: bool = Field(default=False)
    DEBUG_EXECUTION_LOGS: bool = Field(default=False)

    # Streaming
    STREAMING_ENABLED: bool = Field(default_factory=lambda: RuntimeExecutorConfig.ENABLE_STREAMING)
    STREAMING_CHUNK_SIZE: int = Field(default=100, ge=1)

    # Custom settings
    CUSTOM_SETTINGS: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(validate_assignment=True, extra="allow")

    @classmethod
    def from_environment(cls) -> ExecutorConfig:
        """
        환경변수에서 설정 생성.

        Returns:
            환경변수가 적용된 ExecutorConfig 인스턴스
        """
        return cls(
            MAX_ITERATIONS=_get_env_int("EXECUTOR_MAX_ITERATIONS", RuntimeExecutorConfig.MAX_ITERATIONS),
            MAX_RECURSIVE_ITERATIONS=_get_env_int(
                "EXECUTOR_MAX_RECURSIVE_ITERATIONS", RuntimeExecutorConfig.MAX_RECURSIVE_ITERATIONS
            ),
            MAX_SELF_INVOKES=_get_env_int("EXECUTOR_MAX_SELF_INVOKES", 100),
            MAX_MESSAGE_PREVIEW_LENGTH=_get_env_int("EXECUTOR_MAX_MESSAGE_PREVIEW", 200),
            MAX_LOG_SUMMARY_LENGTH=_get_env_int(
                "EXECUTOR_MAX_LOG_SUMMARY", RuntimeExecutorConfig.MAX_LOG_SUMMARY_LENGTH
            ),
            MAX_TOOL_RESULT_LENGTH=_get_env_int(
                "EXECUTOR_MAX_TOOL_RESULT", RuntimeExecutorConfig.MAX_TOOL_RESULT_LENGTH
            ),
            MAX_PARALLEL_TOOL_BATCH_SIZE=_get_env_int(
                "EXECUTOR_MAX_PARALLEL_TOOL_BATCH_SIZE",
                RuntimeExecutorConfig.MAX_PARALLEL_TOOL_BATCH_SIZE,
            ),
            TOOL_EXECUTION_TIMEOUT=_get_env_int("EXECUTOR_TOOL_TIMEOUT", RuntimeExecutorConfig.TOOL_TIMEOUT),
            LLM_REQUEST_TIMEOUT=_get_env_int("EXECUTOR_LLM_TIMEOUT", RuntimeExecutorConfig.LLM_TIMEOUT),
            LLM_STREAM_FIRST_CHUNK_TIMEOUT=_get_env_optional_positive_int(
                "EXECUTOR_LLM_STREAM_FIRST_CHUNK_TIMEOUT",
                RuntimeExecutorConfig.LLM_STREAM_FIRST_CHUNK_TIMEOUT,
            ),
            DEBUG_MESSAGES=_get_env_bool("EXECUTOR_DEBUG_MESSAGES", False),
            DEBUG_TOOL_CALLS=_get_env_bool("EXECUTOR_DEBUG_TOOL_CALLS", False),
            DEBUG_EXECUTION_LOGS=_get_env_bool("EXECUTOR_DEBUG_EXECUTION_LOGS", False),
            STREAMING_ENABLED=_get_env_bool("EXECUTOR_ENABLE_STREAMING", RuntimeExecutorConfig.ENABLE_STREAMING),
            STREAMING_CHUNK_SIZE=_get_env_int("EXECUTOR_STREAMING_CHUNK_SIZE", 100),
        )


# ============================================================================
# 기본 설정 인스턴스 (하위 호환성)
# ============================================================================

# 환경변수가 적용된 기본 설정
DEFAULT_CONFIG = ExecutorConfig.from_environment()


# ============================================================================
# Factory Functions
# ============================================================================


def get_config(overrides: dict[str, Any] | None = None, user_config: dict[str, Any] | None = None) -> ExecutorConfig:
    """
    설정 가져오기 (우선순위: overrides > user_config > env > default).

    Args:
        overrides: 명시적 오버라이드 (최우선)
        user_config: 사용자 설정 (DB에서 로드)

    Returns:
        ExecutorConfig 인스턴스
    """
    # 기본값 (환경변수 포함)
    config_dict = DEFAULT_CONFIG.model_dump()

    # 사용자 설정 적용
    if user_config:
        for key, value in user_config.items():
            # snake_case → UPPER_CASE 변환
            config_key = key.upper()
            if config_key in config_dict:
                if config_dict[config_key] != value:
                    logger.debug(f"[Config] User override: {config_key} = {value}")
                config_dict[config_key] = value
            # 원본 키도 시도
            elif key in config_dict:
                if config_dict[key] != value:
                    logger.debug(f"[Config] User override: {key} = {value}")
                config_dict[key] = value

    # 명시적 오버라이드 적용 (최우선)
    if overrides:
        for key, value in overrides.items():
            if key in config_dict:
                if config_dict[key] != value:
                    logger.debug(f"[Config] Explicit override: {key} = {value}")
                config_dict[key] = value

    return ExecutorConfig(**config_dict)


def load_user_config_from_db(db_config: Any) -> dict[str, Any]:
    """
    데이터베이스 설정을 dict로 변환.

    Args:
        db_config: DB 설정 객체 (UserExecutorConfig 등)

    Returns:
        설정 딕셔너리
    """
    if not db_config:
        return {}

    # None 값 필터링
    config = {}
    field_mappings = {
        "max_iterations": "MAX_ITERATIONS",
        "max_recursive_iterations": "MAX_RECURSIVE_ITERATIONS",
        "max_self_invokes": "MAX_SELF_INVOKES",
        "max_message_preview_length": "MAX_MESSAGE_PREVIEW_LENGTH",
        "max_log_summary_length": "MAX_LOG_SUMMARY_LENGTH",
        "max_tool_result_length": "MAX_TOOL_RESULT_LENGTH",
        "tool_execution_timeout": "TOOL_EXECUTION_TIMEOUT",
        "llm_request_timeout": "LLM_REQUEST_TIMEOUT",
        "debug_messages": "DEBUG_MESSAGES",
        "debug_tool_calls": "DEBUG_TOOL_CALLS",
        "debug_execution_logs": "DEBUG_EXECUTION_LOGS",
        "streaming_enabled": "STREAMING_ENABLED",
        "streaming_chunk_size": "STREAMING_CHUNK_SIZE",
        "custom_settings": "CUSTOM_SETTINGS",
    }

    for db_field, config_key in field_mappings.items():
        value = getattr(db_config, db_field, None)
        if value is not None:
            config[config_key] = value

    return config


# ============================================================================
# 하위 호환성 함수
# ============================================================================


def get_config_from_env() -> dict[str, Any]:
    """
    환경변수에서 설정 가져오기 (레거시 호환).

    새 코드에서는 ExecutorConfig.from_environment() 사용 권장.
    """
    return DEFAULT_CONFIG.model_dump()
