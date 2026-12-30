"""JSONB validation models: cognitive pipeline (graph) schemas."""

from __future__ import annotations

import logging
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.execution.processor_type_normalizer import (
    ProcessorTypeNormalizationError,
    normalize_processor_type,
)

from kait_os_main.core.orchestration.graph.execution.parallel_policy import (
    ParallelAggregationMode,
    ParallelExecutionPolicy,
)

from kait_os_main.core.orchestration.graph.edges.target_resolution import resolve_parallel_targets

logger = logging.getLogger(__name__)


class NodeConfigSchema(BaseModel):
    """그래프 노드 설정"""

    type: Literal[
        "processor",
        "llm_node",
        "tool_node",
        "script_node",
        "hitl_node",
        "merge_node",
        "api_node",
        "subgraph_node",
        "input_node",
        "output_node",
        "note_node",
        "sandbox_node",
        "input",
        "output",
        "sandbox",
    ]

    processor_id: UUID | None = None
    processor_type: str | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_removed_node_local_routing_fields(cls, value):
        if not isinstance(value, dict):
            return value

        removed_fields = [field for field in ("next_node_id", "edge") if field in value]
        if removed_fields:
            raise ValueError(
                "removed node-local routing fields are not allowed: "
                + ", ".join(removed_fields)
                + " (use edges[])."
            )
        return value

    @field_validator("processor_type", mode="before")
    @classmethod
    def validate_processor_type(cls, value):
        if value is None:
            return value
        try:
            value = normalize_processor_type(value)
        except ProcessorTypeNormalizationError as exc:
            raise ValueError(str(exc)) from exc
        valid_values = {pt.value for pt in ProcessorType}
        if value not in valid_values:
            logger.warning("Unknown processor_type: %s. Valid: %s", value, valid_values)
        return value

    model: str | None = None
    provider: str | None = None
    llm_config: dict[str, Any] | None = None

    tool_name: str | None = None
    tool_config: dict[str, Any] | None = None

    config: dict[str, Any] | None = None

    name: str | None = None
    description: str | None = None
    label: str | None = None
    x: float | None = None
    y: float | None = None
    is_terminal: bool | None = None
    response_segments: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_node_type(self):
        if self.type == "processor" and not self.processor_id:
            raise ValueError("processor node must have processor_id")
        return self

    @field_serializer("processor_id", when_used="json")
    def serialize_uuid(self, value: UUID | None) -> str | None:
        return str(value) if value else None


class EdgeConfigSchema(BaseModel):
    """그래프 엣지 설정"""

    id: str | None = None
    source: str
    target: str | None = None
    type: Literal["linear", "conditional", "selective", "parallel", "cyclic", "await", "error", "interrupt", "routing"]

    source_handle: str | None = None
    target_handle: str | None = None
    data: dict[str, Any] | None = None

    conditions: list[dict[str, Any]] | None = None
    default_node_id: str | None = None
    evaluation_mode: Literal["first_match", "all_matches", "priority"] | None = "first_match"

    routes: dict[str, str | dict[str, Any]] | None = None
    fallback_node_id: str | None = None

    targets: list[str] | dict[str, str | dict[str, Any]] | None = None

    @model_validator(mode="after")
    def validate_target_collection_shape(self):
        if isinstance(self.targets, dict) and self.type not in {"selective", "routing"}:
            raise ValueError(f"{self.type} targets must be a list")
        return self
    merge_node: str | None = None
    merge_node_id: str | None = None
    aggregation_mode: str | None = Field("wait_all", strict=True, min_length=1)
    timeout_seconds: float | None = Field(None, gt=0, strict=True)
    continue_on_error: bool = Field(True, strict=True)
    max_concurrent: int | None = Field(None, ge=1, strict=True)

    @model_validator(mode="after")
    def validate_parallel_policy(self):
        if self.type != "parallel":
            return self
        edge = self.model_dump(exclude_unset=True)
        try:
            resolve_parallel_targets(edge)
            policy = ParallelExecutionPolicy.from_edge(edge)
        except (TypeError, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        merge_node = ParallelExecutionPolicy.resolve_merge_node(edge)
        if policy.mode is ParallelAggregationMode.MERGE and not merge_node:
            raise ValueError("Parallel merge mode requires merge_node or merge_node_id")
        return self

    cycle_strategy: Literal[
        "fixed_count", "conditional", "time_based", "exponential_backoff", "adaptive", "manual"
    ] | None = None
    max_iterations: int | None = Field(None, ge=1, le=100)
    exit: str | None = None
    strategy: str | None = None

    model_config = ConfigDict(extra="allow")


class CognitivePipelineSchema(BaseModel):
    """AIInstance.cognitive_pipeline 스키마"""

    schema_version: str = "1.0"
    nodes: dict[str, NodeConfigSchema]
    edges: list[EdgeConfigSchema]
    entry_node_id: str

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_entry_node(self):
        if self.entry_node_id not in self.nodes:
            raise ValueError(f"entry_node_id '{self.entry_node_id}' not found in nodes")
        return self

    @model_validator(mode="after")
    def validate_edge_sources(self):
        for edge in self.edges:
            if edge.source not in self.nodes:
                raise ValueError(f"edge source '{edge.source}' not found in nodes")
            if edge.target and edge.target not in self.nodes:
                raise ValueError(f"edge target '{edge.target}' not found in nodes")
        return self


__all__ = ["NodeConfigSchema", "EdgeConfigSchema", "CognitivePipelineSchema"]
