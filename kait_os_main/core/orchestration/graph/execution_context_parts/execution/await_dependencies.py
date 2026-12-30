from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ...execution.context_keys import AWAIT_INCLUDE_MAP, AWAIT_RECEIVED

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from kait_os_main.core.orchestration.graph.execution_context import ExecutionContext


class ExecutionContextAwaitMixin:
    """Await dependency lifecycle behavior for ExecutionContext."""

    def init_await_dependencies(self, await_info: dict[str, dict[str, Any]]) -> None:
        dependencies: dict[str, list[str]] = {}
        include_maps: dict[str, dict[str, bool]] = {}

        for node_id, info in await_info.items():
            dependencies[node_id] = info.get("sources", [])
            include_maps[node_id] = info.get("include_map", {})

        self.await_dependencies = dependencies
        self.set_cache(AWAIT_INCLUDE_MAP, include_maps)
        self.await_received = {}

        logger.info("🔄 [ExecutionContext] Initialized await dependencies for %d nodes", len(dependencies))
        for node_id, sources in dependencies.items():
            logger.debug("   → Node '%s' awaits %d sources: %s", node_id, len(sources), sources)

    async def record_await_completion(self, completed_node_id: str, output: Any):
        """노드 완료 시 await 대기 중인 노드들에게 알림 (Thread-safe)"""
        from kait_os_main.core.orchestration.graph.execution_context import (
            AwaitCompletionResult,
            AwaitProgressInfo,
        )

        async with self._lock:
            dependencies = self.await_dependencies
            received = self.await_received
            ready_nodes: list[str] = []
            progress_updates: list[AwaitProgressInfo] = []

            logger.debug("📥 [ExecutionContext] Node '%s' completed, checking await listeners...", completed_node_id)
            for waiting_node, sources in dependencies.items():
                if completed_node_id not in sources:
                    continue

                if waiting_node not in received:
                    received[waiting_node] = {}
                received[waiting_node][completed_node_id] = output

                received_sources = list(received[waiting_node].keys())
                pending_sources = [s for s in sources if s not in received[waiting_node]]
                all_received = all(src in received[waiting_node] for src in sources)

                logger.info(
                    "   → Node '%s' (Wait): received %d/%d sources (received: %s, pending: %s)",
                    waiting_node,
                    len(received_sources),
                    len(sources),
                    received_sources,
                    pending_sources,
                )

                progress_info = AwaitProgressInfo(
                    waiting_node_id=waiting_node,
                    completed_source_id=completed_node_id,
                    received_count=len(received_sources),
                    total_count=len(sources),
                    pending_sources=pending_sources,
                    is_ready=all_received,
                )
                progress_updates.append(progress_info)

                if all_received:
                    ready_nodes.append(waiting_node)
                    logger.debug(
                        "   ✅ Node '%s' is now READY (all %d await sources completed)",
                        waiting_node,
                        len(sources),
                    )
                else:
                    logger.debug(
                        "   ⏳ Node '%s' still waiting for %d more source(s)",
                        waiting_node,
                        len(pending_sources),
                    )

            self.await_received = received
            self.traces.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "sequence": self.next_sequence(),
                    "event": "await_completed",
                    "node_id": completed_node_id,
                    "details": {
                        "ready_nodes": ready_nodes,
                        "progress": [
                            {
                                "waiting_node": p.waiting_node_id,
                                "count": f"{p.received_count}/{p.total_count}",
                                "is_ready": p.is_ready,
                            }
                            for p in progress_updates
                        ],
                    },
                }
            )

            return AwaitCompletionResult(
                ready_nodes=ready_nodes,
                progress_updates=progress_updates,
            )

    async def update_run_cache(self, key: str, value: Any) -> None:
        async with self._lock:
            self.set_cache(key, value)
            self.traces.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "sequence": self.next_sequence(),
                    "event": "run_cache_updated",
                    "details": {"key": key, "value_preview": str(value)[:100]},
                }
            )

    async def get_run_cache(self, key: str, default: Any = None) -> Any:
        async with self._lock:
            return self.get_cache(key, default)

    async def atomic_increment(self, key: str, delta: int = 1) -> int:
        async with self._lock:
            current = self.get_cache(key, 0)
            if not isinstance(current, (int, float)):
                current = 0
            new_val = current + delta
            self.set_cache(key, new_val)
            self.traces.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "sequence": self.next_sequence(),
                    "event": "run_cache_incremented",
                    "details": {"key": key, "new_value": new_val},
                }
            )
            return new_val

    def has_await_dependencies(self, node_id: str) -> bool:
        return node_id in self.await_dependencies

    def are_await_dependencies_satisfied(self, node_id: str) -> bool:
        dependencies = self.await_dependencies
        received = self.await_received
        if node_id not in dependencies:
            return True
        sources = dependencies[node_id]
        node_received = received.get(node_id, {})
        return all(src in node_received for src in sources)

    def get_unmet_dependencies(self, node_id: str) -> list[str]:
        dependencies = self.await_dependencies
        received = self.await_received
        if node_id not in dependencies:
            logger.warning("[ExecutionContext] get_unmet_dependencies: node_id '%s' not found in AWAIT_DEPENDENCIES", node_id)
            return []
        sources = dependencies[node_id]
        node_received = received.get(node_id, {})
        unmet = [src for src in sources if src not in node_received]
        logger.info("[ExecutionContext] Node '%s' unmet dependencies: %s (Total deps which are required: %s)", node_id, unmet, sources)
        return unmet

    def get_await_merged_input(self, node_id: str, format_style: str = "text") -> Any:
        dependencies = self.await_dependencies
        include_maps = self.get_cache(AWAIT_INCLUDE_MAP, {})
        received = self.await_received
        if node_id not in dependencies:
            return self.current_input

        sources = dependencies[node_id]
        include_map = include_maps.get(node_id, {})
        node_received = received.get(node_id, {})
        merged_outputs: list[tuple[str, Any]] = []
        merged_dict: dict[str, Any] = {}

        for src in sources:
            if include_map.get(src, True):
                output = node_received.get(src)
                if output is not None:
                    merged_outputs.append((src, output))
                    merged_dict[src] = output

        if len(merged_outputs) == 1:
            return merged_outputs[0][1]
        if format_style == "dict":
            return merged_dict
        if format_style == "list":
            return [output for _, output in merged_outputs]

        import json

        parts: list[str] = []
        for _, output in merged_outputs:
            if isinstance(output, (dict, list)):
                output_str = json.dumps(output, ensure_ascii=False, indent=2)
            else:
                output_str = str(output) if output is not None else ""
            parts.append(output_str)
        return "\n---\n".join(parts)

    async def clear_await_for_node(self, node_id: str) -> None:
        """Clear cycle-local progress while preserving the graph's await definition."""
        async with self._lock:
            if node_id in self.await_received:
                del self.await_received[node_id]
                logger.debug("[ExecutionContext] Cleared await progress for executed node '%s'", node_id)
            self.set_cache(AWAIT_RECEIVED, self.await_received)

    def get_await_dependencies_dict(self) -> dict[str, list[str]]:
        return self.await_dependencies

    def merge_await_state(self, other_ctx: "ExecutionContext") -> None:
        branch_received = other_ctx.await_received
        if not branch_received:
            return
        for node_id, sources in branch_received.items():
            if node_id not in self.await_received:
                self.await_received[node_id] = {}
            self.await_received[node_id].update(sources)
            logger.debug(
                "[ExecutionContext] Merged await_received for node '%s': %s",
                node_id,
                list(sources.keys()),
            )
