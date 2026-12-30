"""
Executor runtime configuration
"""

import os
from typing import Any

from kait_os_main.config.bootstrap import load_env
from kait_os_main.core.common.env_flags import is_truthy_env_var

load_env()


def _get_optional_positive_int_env(key: str) -> int | None:
    raw = os.getenv(key)
    if raw is None:
        return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


class ExecutorConfig:
    """Executor runtime configuration

    MAX_ITERATIONS: 도구 재귀 호출 최대 횟수
        - 0 = 무제한 sentinel (기본값)
        - 프로세서 config.max_iterations로 개별 설정 가능
        - 환경변수 EXECUTOR_MAX_ITERATIONS로 글로벌 기본값 설정 가능
        - 양수 설정값은 runtime에서 숨은 더 작은 상한으로 축소하지 않음
    """

    # Iteration limits (MAX_ITERATIONS=0 retains the historical unlimited sentinel)
    MAX_ITERATIONS: int = int(os.getenv("EXECUTOR_MAX_ITERATIONS", "0"))
    MAX_RECURSIVE_ITERATIONS: int = int(os.getenv("EXECUTOR_MAX_RECURSIVE_ITERATIONS", "0"))
    MAX_PIPELINE_STEPS: int = int(os.getenv("PIPELINE_MAX_STEPS", "50"))

    # Timeouts (seconds, 0 = unlimited)
    # Tool execution has no global hard cap by default; set EXECUTOR_TOOL_TIMEOUT to apply one.
    TOOL_TIMEOUT: int = int(os.getenv("EXECUTOR_TOOL_TIMEOUT", "0"))
    LLM_TIMEOUT: int = int(os.getenv("EXECUTOR_LLM_TIMEOUT", "600"))
    LLM_STREAM_FIRST_CHUNK_TIMEOUT: int | None = _get_optional_positive_int_env(
        "EXECUTOR_LLM_STREAM_FIRST_CHUNK_TIMEOUT"
    )
    PIPELINE_TIMEOUT: int = int(os.getenv("PIPELINE_TIMEOUT_SECONDS", "300"))

    # Token limits. Output 0 means adaptive provider policy (known max-10K, unknown 20K).
    MAX_INPUT_TOKENS: int = int(os.getenv("EXECUTOR_MAX_INPUT_TOKENS", "128000"))
    MAX_OUTPUT_TOKENS: int = int(os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS", "0"))
    MAX_TOTAL_TOKENS: int = int(os.getenv("EXECUTOR_MAX_TOTAL_TOKENS", "0"))

    # Message limits
    MAX_LOG_SUMMARY_LENGTH: int = int(os.getenv("EXECUTOR_MAX_LOG_SUMMARY", "50000"))
    MAX_TOOL_RESULT_LENGTH: int = int(os.getenv("EXECUTOR_MAX_TOOL_RESULT", "1000000"))
    MAX_PARALLEL_TOOL_BATCH_SIZE: int = (
        _get_optional_positive_int_env("EXECUTOR_MAX_PARALLEL_TOOL_BATCH_SIZE") or 10
    )

    # Session compaction policy (prompt overflow recovery)
    ENABLE_AUTO_COMPACTION: bool = is_truthy_env_var("EXECUTOR_ENABLE_AUTO_COMPACTION", default="false")
    COMPACTION_RECOVERY_TARGET_RATIO: float = float(os.getenv("EXECUTOR_COMPACTION_RECOVERY_TARGET_RATIO", "0.9"))
    PROMPT_TRIM_TARGET_RATIO: float = float(os.getenv("EXECUTOR_PROMPT_TRIM_TARGET_RATIO", "1.0"))
    # Summary generation reserve is independent from persisted-summary ceilings.
    # A zero char ceiling means no local truncation; provider/model capacity remains
    # the authority for the isolated summary request.
    COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS: int = int(
        os.getenv("EXECUTOR_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS", "100000")
    )
    COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT: bool = (
        "EXECUTOR_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS" in os.environ
    )
    COMPACTION_SUMMARY_MAX_CHARS: int = int(os.getenv("EXECUTOR_COMPACTION_SUMMARY_MAX_CHARS", "0"))
    COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS: int = int(
        os.getenv("EXECUTOR_COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS", "600")
    )
    COMPACTION_TRANSCRIPT_MAX_CHARS: int = int(os.getenv("EXECUTOR_COMPACTION_TRANSCRIPT_MAX_CHARS", "120000"))

    # Feature flags
    ENABLE_STREAMING: bool = is_truthy_env_var("EXECUTOR_ENABLE_STREAMING", default="true")
    ENABLE_TOOL_RECURSION: bool = is_truthy_env_var("EXECUTOR_ENABLE_TOOL_RECURSION", default="true")
    # LLM tool calling 기본 동작을 병렬 우선 모드로 고정
    # (필요 시 EXECUTOR_ENABLE_PARALLEL_TOOLS=false로 직렬 모드 전환 가능)
    ENABLE_PARALLEL_TOOLS: bool = is_truthy_env_var("EXECUTOR_ENABLE_PARALLEL_TOOLS", default="true")
    ENABLE_CACHING: bool = is_truthy_env_var("EXECUTOR_ENABLE_CACHING", default="true")

    # Debug settings
    DEBUG_MESSAGES: bool = is_truthy_env_var("EXECUTOR_DEBUG_MESSAGES", default="false")
    DEBUG_TOOL_CALLS: bool = is_truthy_env_var("EXECUTOR_DEBUG_TOOL_CALLS", default="false")

    # Streaming
    STREAMING_CHUNK_SIZE: int = int(os.getenv("EXECUTOR_STREAMING_CHUNK_SIZE", "100"))

    # Error handling
    RETRY_COUNT: int = int(os.getenv("EXECUTOR_RETRY_COUNT", "3"))
    RETRY_DELAY: int = int(os.getenv("EXECUTOR_RETRY_DELAY", "1"))
    FAIL_FAST: bool = is_truthy_env_var("EXECUTOR_FAIL_FAST", default="false")

    @classmethod
    def to_dict(cls) -> dict[str, Any]:
        """Convert to dictionary"""
        return {
            key: getattr(cls, key) for key in dir(cls) if not key.startswith("_") and not callable(getattr(cls, key))
        }

    @classmethod
    def get_limits(cls) -> dict[str, Any]:
        """Get all limit configurations"""
        return {
            "max_iterations": cls.MAX_ITERATIONS,
            "max_recursive_iterations": cls.MAX_RECURSIVE_ITERATIONS,
            "max_pipeline_steps": cls.MAX_PIPELINE_STEPS,
            "tool_timeout": cls.TOOL_TIMEOUT,
            "llm_timeout": cls.LLM_TIMEOUT,
            "llm_stream_first_chunk_timeout": cls.LLM_STREAM_FIRST_CHUNK_TIMEOUT,
            "pipeline_timeout": cls.PIPELINE_TIMEOUT,
            "max_input_tokens": cls.MAX_INPUT_TOKENS,
            "max_output_tokens": cls.MAX_OUTPUT_TOKENS,
            "max_total_tokens": cls.MAX_TOTAL_TOKENS,
            "max_parallel_tool_batch_size": cls.MAX_PARALLEL_TOOL_BATCH_SIZE,
            "compaction_recovery_target_ratio": cls.COMPACTION_RECOVERY_TARGET_RATIO,
            "prompt_trim_target_ratio": cls.PROMPT_TRIM_TARGET_RATIO,
            "compaction_summary_output_reserve_tokens": cls.COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS,

            "compaction_summary_output_reserve_explicit": cls.COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT,
            "compaction_summary_max_chars": cls.COMPACTION_SUMMARY_MAX_CHARS,
            "compaction_summary_stream_timeout_seconds": cls.COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS,
            "compaction_transcript_max_chars": cls.COMPACTION_TRANSCRIPT_MAX_CHARS,
        }
