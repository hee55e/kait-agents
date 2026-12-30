"""
Recursion 패키지 - 도구 호출 재귀 루프를 위한 컴포넌트

Phase 1 완료: 상태/타입 분리 (레거시 부채 없음)

디렉토리 구조:
  recursion/
  ├── __init__.py      # 이 파일 (re-export)
  ├── state.py         # RecursionStatus, RecursionState
  └── exceptions.py    # RecursionCancelledException, RecursionHITLInterrupt, HITLResumeInfo

하위 호환성:
  기존 import 경로 유지:
    from kait_os_main.core.execution.processor_types.mixins.recursion import RecursionMixin
    from kait_os_main.core.execution.processor_types.mixins.recursion import RecursionState
"""

# ============================================================================
# Phase 1: 분리된 상태/예외 타입 (새 모듈에서 직접 import)
# ============================================================================
from .state import RecursionStatus, RecursionState
from .exceptions import (
    RecursionCancelledException,
    RecursionHITLInterrupt,
    HITLResumeInfo,
)

# ============================================================================
# 메인 믹스인 (Orchestrator Logic)
# ============================================================================
from .loop import RecursionMixin

# ============================================================================
# Phase 2: 스트리밍 헬퍼 함수
# ============================================================================
from .streaming import (
    build_tool_preview_info,
    build_pre_execution_tool_event,
)

# ============================================================================
# Phase 2: HITL 헬퍼 함수
# ============================================================================
from .hitl import (
    HITLResumeResult,
    prepare_hitl_resume,
    build_hitl_rejection_event,
    build_hitl_resumed_event,
)

# ============================================================================
# Phase 2: 도구 실행 헬퍼 함수
# ============================================================================
from .tool_execution import (
    process_tool_execution_events,
    add_tool_result_to_messages,
    finalize_batched_tool_results,
)

__all__ = [
    # 상태 타입 (Phase 1 분리 완료)
    "RecursionStatus",
    "RecursionState",
    # 예외 (Phase 1 분리 완료)
    "RecursionCancelledException",
    "RecursionHITLInterrupt",
    "HITLResumeInfo",
    # 메인 믹스인 (Phase 2에서 분리 예정)
    "RecursionMixin",
    # 헬퍼 함수
    "add_tool_result_to_messages",
    "finalize_batched_tool_results",
    # Phase 2: 스트리밍 헬퍼
    "build_tool_preview_info",
    "build_pre_execution_tool_event",
    # Phase 2: HITL 헬퍼
    "HITLResumeResult",
    "prepare_hitl_resume",
    "build_hitl_rejection_event",
    "build_hitl_resumed_event",
    # Phase 2: 도구 실행 헬퍼
    "process_tool_execution_events",
]
