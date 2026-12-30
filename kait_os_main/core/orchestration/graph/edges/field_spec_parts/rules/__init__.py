"""Rule catalog for field specification internal domain."""

from .catalog import (
    AWAIT_SPEC,
    CONDITIONAL_SPEC,
    CYCLIC_SPEC,
    EDGE_SPECS,
    ERROR_SPEC,
    INTERRUPT_SPEC,
    LINEAR_SPEC,
    PARALLEL_SPEC,
    ROUTING_SPEC,
    SELECTIVE_SPEC,
)

__all__ = [
    "LINEAR_SPEC",
    "SELECTIVE_SPEC",
    "CONDITIONAL_SPEC",
    "PARALLEL_SPEC",
    "CYCLIC_SPEC",
    "ERROR_SPEC",
    "ROUTING_SPEC",
    "INTERRUPT_SPEC",
    "AWAIT_SPEC",
    "EDGE_SPECS",
]
