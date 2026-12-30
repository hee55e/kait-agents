# 파일명: core/orchestration/graph/edges/__init__.py
"""
Edge System - 그래프 실행 흐름 제어
각 엣지 타입은 독립적인 파일로 관리되어 명확성과 확장성 제공

Edge Types:
- LinearEdge: 단순 순차 연결
- ConditionalEdge: 조건 기반 분기
- RoutingEdge: configured routing protocol 기반 분기
- SelectiveEdge: processor-selected command/output/quality 기반 분기
- ParallelEdge: 병렬 실행
- CyclicEdge: 반복/재시도
- ErrorEdge: 에러 핸들링
- InterruptEdge: Human-in-the-loop 인터럽트
"""

from .base import EdgeBase
from .factory import EdgeFactory
from .types.conditional import ConditionalEdge, ConditionOperator
from .types.cyclic import CycleStrategy, CyclicEdge
from .types.error import ErrorEdge, ErrorStrategy
from .types.interrupt import INTERRUPT_SIGNAL, InterruptEdge, InterruptType
from .types.linear import LinearEdge
from .types.parallel import AggregationMode, ParallelEdge
from .types.routing import RoutingEdge, RoutingMode

from .types.selective import SelectiveEdge

__all__ = [
    # Base
    "EdgeBase",
    # Core edges
    "LinearEdge",
    "ConditionalEdge",
    "ConditionOperator",
    "RoutingEdge",
    "RoutingMode",
    "ParallelEdge",
    "AggregationMode",
    "CyclicEdge",
    "CycleStrategy",
    "ErrorEdge",
    "ErrorStrategy",
    "InterruptEdge",  # Human-in-the-loop
    "InterruptType",
    "INTERRUPT_SIGNAL",
    # Factory
    "EdgeFactory",
    "SelectiveEdge",
]
