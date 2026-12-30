"""
Runtime data models for processor execution.

실행 시점 데이터 계약만 담당합니다.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.core.common.enums import HITLInputType, MergeStrategy


class MergeConfig(BaseModel):
    """
    MergeNode 설정.
    """

    strategy: MergeStrategy = MergeStrategy.DICT
    separator: str = "\n---\n"  # concat 전략에서 사용
    custom_code: str | None = None  # custom 전략에서 사용

    model_config = ConfigDict(use_enum_values=True)


class HITLConfig(BaseModel):
    """
    HITLNode 설정.
    """

    input_type: HITLInputType = HITLInputType.APPROVAL
    prompt: str | None = None
    choices: list[str] | None = None  # choice 타입에서 사용
    default_choice: str | None = None
    timeout_seconds: int = Field(default=600, ge=60, le=86400)  # 1분 ~ 24시간
    allow_modification: bool = False

    # 분기 설정
    continue_node_id: str | None = None
    reject_node_id: str | None = None

    model_config = ConfigDict(use_enum_values=True)


class ExecutionContextData(BaseModel):
    """
    실행 컨텍스트 데이터 (context 파라미터의 타입 정의).

    ProcessorType.execute()의 context 파라미터에 전달되는 데이터.
    """

    # 세션 정보
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None

    # 실행 상태
    execution_id: str | None = None
    current_step: int = 0
    current_node_id: str | None = None

    # 히스토리
    messages: list[dict[str, Any]] = Field(default_factory=list)

    # 캐시 (이전 노드 출력)
    run_cache: dict[str, Any] = Field(default_factory=dict)

    # 파이프라인 상태
    pipeline_state: dict[str, Any] = Field(default_factory=dict)

    # DB/User (Optional)
    db: Any | None = None
    user: Any | None = None

    # 재시도 상태
    _retry_count: int = 0

    model_config = ConfigDict(
        extra="allow",
        arbitrary_types_allowed=True,
    )


class ProcessorInputData(BaseModel):
    """
    프로세서 입력 데이터 (input_data 파라미터의 타입 정의).

    이전 노드의 출력 또는 사용자 입력이 여기로 전달됩니다.

    DSL: ProcessorRouter.stream_with_context의 input_data 계약.
    """

    # 텍스트 입력 (primary)
    text: str = ""
    content: str | None = None  # Deprecated alias

    # 멀티모달 입력 (UCF format)
    multimodal_content: list[dict[str, Any]] | None = None

    # 구조화된 입력
    data: dict[str, Any] | None = None

    # 멀티모달 입력 (deprecated)
    images: list[dict[str, Any]] | None = None
    attachments: list[dict[str, Any]] | None = None

    # 메타데이터
    metadata: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    def get_text(self) -> str:
        """텍스트 콘텐츠 추출"""
        return self.text or self.content or ""

    def has_multimodal(self) -> bool:
        """멀티모달 콘텐츠 존재 여부"""
        return bool(self.multimodal_content or self.images or self.attachments)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProcessorInputData:
        """Create from deprecated dict format."""
        return cls(**{k: v for k, v in data.items()})

    def to_dict(self) -> dict[str, Any]:
        """Convert to deprecated dict format for backward compatibility."""
        return {
            "text": self.text,
            "multimodal_content": self.multimodal_content,
        }


class ProcessorRuntimeContext(BaseModel):
    """
    프로세서 실행 컨텍스트 (context 파라미터의 타입 정의).

    ProcessorRouter가 빌드하는 type_context의 타입 안전 버전.

    DSL: ProcessorType.execute/stream의 context 계약.
    """

    # Core identifiers
    session_id: str | None = None
    ai_instance_id: str | None = None

    # Processor reference (ProcessorUnit instance)
    processor: Any | None = None

    # Database session (optional for DB-Optional architecture)
    db: Any | None = None

    # User object
    user: Any | None = None

    # Built context from ContextBuilder (BuildContextResponse)
    context: Any | None = None

    # Execution metadata
    execution_logs: list[dict[str, Any]] = Field(default_factory=list)
    step: int = Field(default=1, ge=1)
    total_steps: int = Field(default=1, ge=1)

    # Multimodal content (duplicated for convenience)
    multimodal_content: list[dict[str, Any]] | None = None

    # Pipeline state reference
    pipeline_state: dict[str, Any] = Field(default_factory=dict)

    # Node-specific configuration (from graph node_data)
    node_config: dict[str, Any] | None = None

    # Execution log service (request-scoped)
    execution_log_service: Any | None = None

    model_config = ConfigDict(
        extra="allow",
        arbitrary_types_allowed=True,
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProcessorRuntimeContext:
        """Create from deprecated dict format."""
        return cls(**{k: v for k, v in data.items()})

    def to_dict(self) -> dict[str, Any]:
        """Convert to deprecated dict format."""
        result = {}
        for field_name in self.model_fields:
            value = getattr(self, field_name)
            if value is not None:
                result[field_name] = value
        return result


class ProcessorResultData(BaseModel):
    """
    프로세서 실행 결과 (반환값의 타입 정의).

    ProcessorType.execute/stream의 반환값 계약.

    DSL: 출력 표준화.
    """

    # Primary output (text or structured)
    output: Any | None = None

    # Response metadata
    metadata: dict[str, Any] | None = None

    # Error information (if any)
    error: str | None = None
    error_type: str | None = None

    model_config = ConfigDict(extra="allow")

    @classmethod
    def success(cls, output: Any, metadata: dict | None = None) -> ProcessorResultData:
        """Factory for successful result."""
        return cls(
            output=output,
            metadata=metadata,
        )

    @classmethod
    def failure(cls, message: str, error_type: str = "ProcessorError") -> ProcessorResultData:
        """Factory for error result."""
        return cls(
            output=None,
            error=message,
            error_type=error_type,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to deprecated dict format."""
        result = {"output": self.output}
        if self.metadata:
            result["metadata"] = self.metadata
        if self.error:
            result["error"] = self.error
            result["error_type"] = self.error_type
        return result

    def is_success(self) -> bool:
        """Check if result represents success."""
        return self.error is None


class GraphNodeData(BaseModel):
    """
    그래프 노드 데이터 (node_data 파라미터의 타입 정의).

    NodeExecutor에 전달되는 노드 설정의 타입 안전 버전.

    DSL: Manifest-driven dispatch를 위한 노드 스키마.
    """

    # Node identification
    type: str = Field(..., description="Node type (llm_node, tool_node, etc.)")

    # Optional fields based on node type
    name: str | None = None
    label: str | None = None
    description: str | None = None

    # Processor reference (for processor_node)
    processor_id: str | None = None

    # LLM node specific
    llm_config: dict[str, Any] | None = None

    # Tool node specific
    tool_name: str | None = None
    tool_config: dict[str, Any] | None = None

    # Flow control
    next_node_id: str | None = None
    paths: dict[str, Any] | None = None

    # Config (generic)
    config: dict[str, Any] | None = None
    config_overrides: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    def get_effective_name(self, node_id: str) -> str:
        """Get effective name with fallback."""
        return self.name or self.label or f"{self.type}_{node_id}"

    def get_effective_config(self) -> dict[str, Any]:
        """Get effective config based on node type."""
        # Priority: config_overrides > type-specific config > generic config
        base: dict[str, Any] = {}

        # Type-specific config
        if self.type == "llm_node" and self.llm_config:
            base = dict(self.llm_config)
        elif self.type == "tool_node" and self.tool_config:
            base = dict(self.tool_config)
        elif self.config:
            base = dict(self.config)

        # Apply overrides
        if self.config_overrides:
            base.update(self.config_overrides)

        return base


class SSEEventData(BaseModel):
    """
    Server-Sent Event 구조.

    스트리밍 응답의 이벤트 타입 정의.

    DSL: 스트리밍 프로토콜 계약.
    """

    event: str = Field(..., description="Event type")
    data: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="allow")

    def to_json(self) -> str:
        """Serialize to JSON string for SSE."""
        import json

        return json.dumps({"event": self.event, "data": self.data}, ensure_ascii=False)

    @classmethod
    def processor_start(cls, step: int, name: str, **kwargs) -> SSEEventData:
        """Factory for processor_start event."""
        return cls(event="processor_start", data={"step": step, "name": name, **kwargs})

    @classmethod
    def processor_end(cls, step: int, name: str, output_length: int = 0) -> SSEEventData:
        """Factory for processor_end event."""
        return cls(event="processor_end", data={"step": step, "name": name, "output_length": output_length})

    @classmethod
    def content(cls, text: str, **kwargs) -> SSEEventData:
        """Factory for content event."""
        return cls(event="content", data={"text": text, **kwargs})

    @classmethod
    def error(cls, message: str, error_type: str = "ProcessorError") -> SSEEventData:
        """Factory for error event."""
        return cls(event="error", data={"message": message, "error_type": error_type})

    @classmethod
    def internal_result(cls, output: Any, metadata: dict | None = None) -> SSEEventData:
        """Factory for _internal_result event."""
        data = {"output": output}
        if metadata:
            data["metadata"] = metadata
        return cls(event="_internal_result", data=data)
