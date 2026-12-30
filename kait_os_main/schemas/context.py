# 파일명: schemas/context.py
"""
Context schemas for ContextBuilder and filter execution.

DSL Readiness: These types serve as the contract between filters and the builder.
A future DSL compiler can validate pipeline_state access statically.
"""

from typing import Any, Literal, NotRequired
from uuid import UUID

from pydantic import BaseModel, Field, SkipValidation, field_validator
from typing_extensions import TypedDict

# ============================================================================
# TypedDict Contracts for DSL Readiness
# ============================================================================


class PipelineStateBase(TypedDict, total=False):
    """
    Core pipeline state fields. Filters read from and write to this structure.

    DSL Contract: These fields are guaranteed to exist or be None.
    A DSL compiler can validate filter access patterns against this schema.
    """

    # Identity
    session_id: UUID | None
    ai_instance_id: UUID | None
    user_id: UUID | None

    # Input
    current_input: Any
    original_user_input: Any
    input_type: str
    attachments: list[Any]
    attachments_current: list[Any]  # Current turn's attachments

    # Execution state
    current_step: int
    total_steps: int
    previous_output: Any
    execution_logs: list[dict[str, Any]]

    # Run cache (node outputs)
    _run_cache: dict[str, Any]

    # Feature flags
    enable_parallel_filters: bool
    disable_auto_activation: bool


class FilterRecordDict(TypedDict, total=False):
    """
    Schema for entries in ContextBuilder.available_filters.

    DSL Contract: Manifest files are validated against this shape.
    """

    filter_type: str
    output_type: str
    entry_point: str
    class_name: str
    module_name: str
    module_file: str
    manifest_path: str
    dependencies: list[str]
    name: str
    source: str  # "filesystem" | "database" | "database_dynamic"
    apply_signature: dict[str, Any]
    auto_activation: dict[str, Any]


class HistoryMessageDict(TypedDict, total=False):
    """
    Standard message format in history_messages.

    Compatible with OpenAI/Anthropic message formats.

    Important:
    history_messages is not only chat text. It also carries boundary/order metadata
    that downstream runtime relies on for session-compaction handoff, token counting,
    and prompt reconstruction. Do not narrow this contract casually.
    """

    role: str  # "user" | "assistant" | "system" | "tool"
    content: str | list[dict[str, Any]]
    name: NotRequired[str]
    sender_type: NotRequired[str]
    message_id: NotRequired[str]
    message_order: NotRequired[int]
    timestamp: NotRequired[str]
    metadata: NotRequired[dict[str, Any]]
    message_metadata: NotRequired[dict[str, Any]]
    tool_call_id: NotRequired[str]
    tool_calls: NotRequired[list[dict[str, Any]]]


# ============================================================================
# Pydantic Models (Runtime Validation)
# ============================================================================


class ContextPart(BaseModel):
    """
    모든 컨텍스트 필터가 반환해야 하는 표준화된 데이터 구조.
    """

    type: Literal[
        "generic_text",
        "system_prompt",
        "chat_history_summary",
        "chat_history_messages",
        "tool_result_log",
        "world_session",  # 월드 세션 컨텍스트
        "pre_input_context",  # 히스토리와 사용자 입력 사이에 투영되는 턴 컨텍스트
        "user_prompt",  # 현재 사용자 입력
        "late_context",  # 사용자 입력 직후에 투영되는 변동성 높은 컨텍스트
    ] = Field(..., description="컨텍스트 조각의 유형")

    content: Any = Field(..., description="텍스트(str), 이미지 URL(dict), JSON 등 실제 내용")

    metadata: dict[str, Any] = Field(default_factory=dict, description="추가 정보 (예: 파일 이름)")

    @field_validator("type", mode="before")
    @classmethod
    def normalize_legacy_type_aliases(cls, value: Any) -> Any:
        text = str(value).strip() if value is not None else value
        if text == "history":
            return "chat_history_messages"
        return text


class BuildContextResponse(BaseModel):
    """
    ContextBuilderService가 최종적으로 반환하는 구조화된 컨텍스트.

    DSL Contract: This is the output shape of ContextBuilder.build_context().
    """

    final_text_prompt: str
    history_messages: list[SkipValidation[HistoryMessageDict]] = Field(default_factory=list)
    history_metadata: dict[str, Any] | None = Field(
        default=None, description="Metadata from chat history filter (e.g., openai_previous_response_id)"
    )
    pre_input_context: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Ordered zero-to-many context sections projected after history and before user input",
    )
    user_prompt: list[dict[str, Any]] | None = Field(
        default=None, description="The structured user prompt from UserPromptFilter (UCF format)"
    )
    late_context: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Ordered zero-to-many late context sections projected after user input",
    )
    system_prompt: str | None = Field(
        default=None, description="System prompt from SystemPromptFilter, separate from other context"
    )
    context_token_trace: dict[str, Any] | None = Field(
        default=None,
        description="ContextBuilder가 생성한 컨텍스트 파트별 추정 토큰 추적 정보",
    )


# ============================================================================
# Type Aliases for External Use
# ============================================================================

# For type hints in ContextBuilder and filters
PipelineState = PipelineStateBase
FilterRecord = FilterRecordDict
