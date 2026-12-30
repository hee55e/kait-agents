"""
KAIT Core Enums - Single Source of Truth for All Type Definitions.

공개 Facade 모듈입니다.
기존 import 경로(`kait_os_main.core.common.enums`)를 유지하면서
구현을 `enums_parts` 하위 모듈로 분리했습니다.
"""

from __future__ import annotations

from .enums_parts import (
    _CONTENT_PART_TYPE_TEXT,
    CheckpointNamespace,
    RecursionCheckpointPhase,
    CheckpointType,
    ChunkType,
    ConfigSource,
    ContentPartType,
    EdgeType,
    ErrorHandling,
    ExecutionBackend,
    ExecutionStatus,
    HITLDecision,
    HITLInputType,
    HITLStatus,
    MergeStrategy,
    NodeType,
    ProcessorType,
    ProviderType,
    RuntimeTransitionReason,
    SegmentCategory,
    runtime_transition_reason_value,
    SegmentType,
    SSEEventType,
    chunk_type_from_str,
    is_persist_by_default,
    segment_type_from_str,
)

__all__ = [
    "SegmentType",
    "ChunkType",
    "SSEEventType",
    "MergeStrategy",
    "CheckpointNamespace",
    "RecursionCheckpointPhase",
    "HITLDecision",
    "HITLInputType",
    "HITLStatus",
    "ErrorHandling",
    "ExecutionBackend",
    "ProcessorType",
    "NodeType",
    "EdgeType",
    "ExecutionStatus",
    "CheckpointType",
    "ProviderType",
    "RuntimeTransitionReason",
    "SegmentCategory",
    "runtime_transition_reason_value",
    "ConfigSource",
    "ContentPartType",
    "_CONTENT_PART_TYPE_TEXT",
    "segment_type_from_str",
    "chunk_type_from_str",
    "is_persist_by_default",
]
