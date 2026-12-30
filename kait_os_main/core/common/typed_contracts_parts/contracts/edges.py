from __future__ import annotations

from typing import Any, NotRequired, Required, TypedDict, Union


class EdgeDataBase(TypedDict, total=False):
    """Base edge data - common fields for all edge types."""

    type: Required[str]  # Edge type (linear, conditional, parallel, etc.)
    source: str  # Source node ID
    target: str  # Target node ID (for linear)
    targets: list[str]  # Target node IDs (for parallel/conditional)


class LinearEdgeData(EdgeDataBase):
    """Linear edge - sequential A → B."""


class ConditionalEdgeData(EdgeDataBase):
    """Conditional edge - if/else branching."""

    condition: str  # Expression to evaluate
    branches: NotRequired[list[dict[str, Any]]]  # Branch definitions


class ParallelEdgeData(EdgeDataBase):
    """Parallel edge - concurrent execution."""

    wait_all: NotRequired[bool]  # Wait for all branches to complete


class SelectiveEdgeData(EdgeDataBase):
    """Selective edge - processor command/output/quality-driven branching."""

    selection_mode: NotRequired[str]  # tool, json, xml/message, auto, quality_based
    options: NotRequired[list[dict[str, Any]]]


class RoutingEdgeData(EdgeDataBase):
    """Routing edge - one configured routing protocol chooses a route."""

    routing_mode: NotRequired[str]  # output_parsing, tool_call, llm_router, semantic
    routes: NotRequired[dict[str, object]]


class CyclicEdgeData(EdgeDataBase):
    """Cyclic edge - loop execution."""

    max_iterations: NotRequired[int]
    break_condition: NotRequired[str]


class ErrorEdgeData(EdgeDataBase):
    """Error handling edge."""

    error_types: NotRequired[list[str]]  # Error types to catch


class InterruptEdgeData(EdgeDataBase):
    """Interrupt edge - HITL integration."""

    resume_from: NotRequired[str]  # Node to resume from


EdgeData = Union[
    LinearEdgeData,
    ConditionalEdgeData,
    ParallelEdgeData,
    SelectiveEdgeData,
    RoutingEdgeData,
    CyclicEdgeData,
    ErrorEdgeData,
    InterruptEdgeData,
    EdgeDataBase,
]


__all__ = [
    "EdgeDataBase",
    "LinearEdgeData",
    "ConditionalEdgeData",
    "ParallelEdgeData",
    "SelectiveEdgeData",
    "RoutingEdgeData",
    "CyclicEdgeData",
    "ErrorEdgeData",
    "InterruptEdgeData",
    "EdgeData",
]

