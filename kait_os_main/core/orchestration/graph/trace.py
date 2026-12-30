"""Execution tracing utilities for the graph scheduler.

The new queue-based executor will emit structured events describing how the
pipeline traverses nodes.  By keeping the data structures in a dedicated
module we can share them between the executor, API endpoints, and any future
visualisation tooling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class NodeTrace:
    """Snapshot describing a single node execution."""

    node_id: str
    processor_id: str | None
    processor_name: str | None
    started_at: datetime = field(default_factory=datetime.utcnow)
    finished_at: datetime | None = None
    input_payload: Any = None
    output_payload: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def mark_finished(self, output: Any = None) -> None:
        self.finished_at = datetime.utcnow()
        if output is not None:
            self.output_payload = output


@dataclass
class ExecutionTrace:
    """Aggregated trace for a single graph run."""

    session_id: str | None
    ai_instance_id: str | None
    nodes: list[NodeTrace] = field(default_factory=list)

    def start_node(
        self,
        node_id: str,
        processor_id: str | None,
        processor_name: str | None,
        input_payload: Any,
        metadata: dict[str, Any] | None = None,
    ) -> NodeTrace:
        trace = NodeTrace(
            node_id=node_id,
            processor_id=processor_id,
            processor_name=processor_name,
            input_payload=input_payload,
            metadata=metadata or {},
        )
        self.nodes.append(trace)
        return trace

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "nodes": [
                {
                    "node_id": node.node_id,
                    "processor_id": node.processor_id,
                    "processor_name": node.processor_name,
                    "started_at": node.started_at.isoformat(),
                    "finished_at": node.finished_at.isoformat() if node.finished_at else None,
                    "metadata": node.metadata,
                }
                for node in self.nodes
            ],
        }
