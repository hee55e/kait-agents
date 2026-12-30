"""Scope a subagent worker execution to its invoking LLM processor.

A worker turn is enqueued on the *same* AI as its parent, so the ordinary
graph load would hand it the parent's whole cognitive pipeline: entry
UTCP/side-effect nodes before the LLM node, and downstream branches after it.
None of that is the worker's job. This module derives an invocation-local
graph that contains exactly one node, the processor that called ``subagent``,
and lets the canonical ``GraphLoader.prepare_graph`` owner finish preparation.
The persisted AI pipeline and processor rows are never modified.

Refusal is fail-closed: a worker whose contract does not name a processor, or
whose processor is not an LLM node of the parent graph, is not run at all.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.agents.worker_contract import SubagentWorkerContract

WORKER_GRAPH_SCOPE_SOURCE = "subagent_worker_scope"


class WorkerGraphScopeError(RuntimeError):
    """The worker cannot be bound to a single invoking LLM processor."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _processor_type_text(processor: Any) -> str:
    value = getattr(processor, "processor_type", None)
    value = getattr(value, "value", value)
    return str(value or "").strip().lower()


def scope_pipeline_graph_to_worker(
    pipeline_graph: Mapping[str, Any] | None,
    processor_map: Mapping[str, Any] | None,
    contract: SubagentWorkerContract,
) -> tuple[dict[str, Any], str, Any]:
    """Return ``(single_node_graph, node_id, processor)`` for the worker's processor."""
    processor_id = str(contract.parent_processor_id or "").strip()
    if not processor_id:
        raise WorkerGraphScopeError(
            "worker contract does not name the invoking processor",
            error_code="subagent_worker_processor_unbound",
        )
    if not isinstance(pipeline_graph, Mapping):
        raise WorkerGraphScopeError("parent pipeline graph is unavailable", error_code="subagent_worker_graph_unavailable")
    nodes = pipeline_graph.get("nodes")
    if not isinstance(nodes, Mapping):
        raise WorkerGraphScopeError("parent pipeline graph has no nodes", error_code="subagent_worker_graph_unavailable")

    matching = [
        (str(node_id), node)
        for node_id, node in nodes.items()
        if isinstance(node, Mapping) and str(node.get("processor_id") or "").strip() == processor_id
    ]
    if not matching:
        raise WorkerGraphScopeError(
            f"invoking processor {processor_id} is not a node of the parent pipeline",
            error_code="subagent_worker_processor_not_in_graph",
        )
    # Bind to the exact occurrence that called: the same ProcessorUnit may sit
    # in several nodes with different local config/caps.
    trusted_node_id = str(contract.parent_node_id or "").strip()
    if trusted_node_id:
        exact = [(node_id, node) for node_id, node in matching if node_id == trusted_node_id]
        if not exact:
            raise WorkerGraphScopeError(
                f"invoking node {trusted_node_id} does not carry processor {processor_id}",
                error_code="subagent_worker_node_mismatch",
            )
        node_id, node = exact[0]
    elif len(matching) > 1:
        raise WorkerGraphScopeError(
            f"processor {processor_id} appears in {len(matching)} nodes and the caller node is unknown",
            error_code="subagent_worker_processor_ambiguous",
        )
    else:
        node_id, node = matching[0]
    processor = (processor_map or {}).get(processor_id)
    if processor is None:
        raise WorkerGraphScopeError(
            f"invoking processor {processor_id} is not loaded",
            error_code="subagent_worker_processor_not_loaded",
        )
    if _processor_type_text(processor) != "llm":
        raise WorkerGraphScopeError(
            f"invoking processor {processor_id} is not an LLM processor",
            error_code="subagent_worker_processor_not_llm",
        )

    scoped: dict[str, Any] = {
        key: copy.deepcopy(value)
        for key, value in pipeline_graph.items()
        if key not in {"nodes", "edges", "entry_node_id"}
    }
    scoped["nodes"] = {node_id: copy.deepcopy(dict(node))}
    scoped["edges"] = []
    scoped["entry_node_id"] = node_id
    scoped["_scope"] = {
        "source": WORKER_GRAPH_SCOPE_SOURCE,
        "worker_id": contract.worker_id,
        "processor_id": processor_id,
        "parent_node_count": len(nodes),
    }
    return scoped, node_id, processor


__all__ = ["WORKER_GRAPH_SCOPE_SOURCE", "WorkerGraphScopeError", "scope_pipeline_graph_to_worker"]
