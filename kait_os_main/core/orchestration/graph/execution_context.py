# 파일명: core/orchestration/graph/execution_context.py
"""
ExecutionContext - 그래프 실행 중 상태 관리
파이프라인 실행에 필요한 모든 컨텍스트 정보를 캡슐화
"""

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.config import config

from .execution_context_parts.execution.await_dependencies import ExecutionContextAwaitMixin
from .execution_context_parts.core.observability import ExecutionContextObservabilityMixin
from .execution_context_parts.runtime.state import ExecutionContextRuntimeMixin

if TYPE_CHECKING:
    from kait_os_main.core.common.segment import OutputSegment


class ParallelSource(str, Enum):
    """병렬 실행의 출처를 구분하는 enum"""

    EDGE = "edge"
    AWAIT = "await"
    NESTED = "nested"


@dataclass
class AwaitProgressInfo:
    """Await 진행 상태 정보 (UI 이벤트용)"""

    waiting_node_id: str
    completed_source_id: str
    received_count: int
    total_count: int
    pending_sources: list[str]
    is_ready: bool


@dataclass
class AwaitCompletionResult:
    """record_await_completion의 반환 타입"""

    ready_nodes: list[str]
    progress_updates: list[AwaitProgressInfo]


@dataclass
class ExecutionContext(
    ExecutionContextObservabilityMixin,
    ExecutionContextRuntimeMixin,
    ExecutionContextAwaitMixin,
):
    """그래프 실행 컨텍스트 - 파이프라인 실행 상태와 데이터 관리"""

    # 기본 식별자
    session_id: str
    ai_instance_id: UUID
    user_id: str | None = None
    execution_id: str | None = None
    turn_id: str | None = None
    input_type: str = "text"

    # 요청별 객체
    user: Any | None = None
    execution_log_service: Any | None = None

    # 실행 상태
    current_input: UniversalContent = ""
    current_metadata: dict[str, Any] | None = None
    initial_input: UniversalContent = ""
    current_step: int = 0
    current_node_id: str | None = None
    total_steps: int = 0

    # 그래프 구조
    pipeline_graph: dict[str, Any] = field(default_factory=dict)
    processor_map: dict[str, Any] = field(default_factory=dict)
    processor_names: list[str] = field(default_factory=list)

    # 실행 기록
    accumulated_logs: list[dict[str, Any]] = field(default_factory=list)
    executed_processors: list[dict[str, Any]] = field(default_factory=list)

    # 추가 데이터
    attachments: list[Any] | None = None
    run_cache: dict[str, Any] = field(default_factory=dict)
    world_session_id: UUID | None = None
    conversation_timestamps: list[dict[str, Any]] = field(default_factory=list)
    parsed_attachments: list[dict[str, Any]] = field(default_factory=list)
    base_context: dict[str, Any] = field(default_factory=dict)
    registry_snapshots: dict[str, Any] = field(default_factory=dict)
    await_dependencies: dict[str, list[str]] = field(default_factory=dict)
    await_received: dict[str, dict[str, Any]] = field(default_factory=dict)
    filter_params: dict[str, Any] | None = None
    request_input_data: dict[str, Any] | None = None

    # 실행 제한
    max_steps: int = field(default_factory=lambda: config.PIPELINE_MAX_STEPS)

    # Segment 수집
    output_segments: list["OutputSegment"] = field(default_factory=list)

    # 병렬 실행 컨텍스트
    parallel_group_id: str | None = None
    parallel_expected_nodes: set | None = None
    parallel_source: ParallelSource | None = None

    # 서브루틴 호출/복귀 지원
    return_stack: list[str] = field(default_factory=list)
    _selected_route_command: dict[str, Any] | None = None

    # 이벤트 시퀀스
    _event_sequence: int = field(default=0)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    # 실행 상세 추적
    traces: list[dict[str, Any]] = field(default_factory=list)
