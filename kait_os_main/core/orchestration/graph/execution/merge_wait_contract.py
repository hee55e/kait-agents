"""Merge/Wait state-machine contract helpers.

This module defines the authoritative rules used by graph runtime to:
1) decide when await nodes become ready, and
2) decide when suspended nodes are real deadlocks.

Code that manipulates await state should call these helpers instead of
duplicating local logic.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


def _unique_in_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


@dataclass(frozen=True)
class SuspendedNodeClassification:
    """Classification result for suspended await nodes.

    deadlocked:
        Nodes that are suspended and still have unmet dependencies.
    resolved:
        Nodes that looked suspended but actually have no unmet dependencies.
    """

    deadlocked: dict[str, list[str]]
    resolved: list[str]


class MergeWaitStateMachineContract:
    """Single source of truth for Merge/Wait runtime rules."""

    @staticmethod
    def get_unmet_dependencies(
        node_id: str,
        *,
        await_dependencies: dict[str, list[str]] | None,
        await_received: dict[str, dict[str, Any]] | None,
    ) -> list[str]:
        """Return unmet await sources for node_id."""
        dependencies = await_dependencies or {}
        received_all = await_received or {}

        sources = dependencies.get(node_id, [])
        if not isinstance(sources, list):
            return []

        node_received = received_all.get(node_id, {})
        if not isinstance(node_received, dict):
            node_received = {}

        return [src for src in sources if src not in node_received]

    @staticmethod
    def collect_ready_nodes(
        *,
        await_dependencies: dict[str, list[str]] | None,
        await_received: dict[str, dict[str, Any]] | None,
        executed_nodes: set[str] | list[str] | None,
        ready_queue: list[str] | None,
        candidate_nodes: Iterable[str] | None = None,
    ) -> list[str]:
        """Collect await nodes that are now ready to execute.

        A node is ready if:
        - it exists in await_dependencies
        - it is not already executed
        - it is not already queued
        - it has no unmet dependencies
        """
        dependencies = await_dependencies or {}
        received = await_received or {}
        executed = set(executed_nodes or [])
        queued = set(ready_queue or [])

        candidates = (
            _unique_in_order(candidate_nodes)
            if candidate_nodes is not None
            else list(dependencies.keys())
        )

        ready: list[str] = []
        for node_id in candidates:
            if node_id not in dependencies:
                continue
            if node_id in executed or node_id in queued:
                continue
            unmet = MergeWaitStateMachineContract.get_unmet_dependencies(
                node_id,
                await_dependencies=dependencies,
                await_received=received,
            )
            if not unmet:
                ready.append(node_id)
        return ready

    @staticmethod
    def classify_suspended_nodes(
        *,
        await_dependencies: dict[str, list[str]] | None,
        await_received: dict[str, dict[str, Any]] | None,
        executed_nodes: set[str] | list[str] | None,
        ready_queue: list[str] | None,
        suspended_nodes: set[str] | list[str] | None,
    ) -> SuspendedNodeClassification:
        """Classify suspended await nodes into deadlocked vs resolved.

        Deadlock node criteria:
        - node is not executed
        - node is not already in ready queue
        - node is either manually suspended OR has any received await data
        - node still has unmet dependencies
        """
        dependencies = await_dependencies or {}
        received_all = await_received or {}
        executed = set(executed_nodes or [])
        queued = set(ready_queue or [])
        suspended = set(suspended_nodes or [])

        deadlocked: dict[str, list[str]] = {}
        resolved: list[str] = []

        for node_id in dependencies.keys():
            if node_id in executed or node_id in queued:
                continue

            received = received_all.get(node_id, {})
            has_progress = isinstance(received, dict) and bool(received)
            if node_id not in suspended and not has_progress:
                continue

            unmet = MergeWaitStateMachineContract.get_unmet_dependencies(
                node_id,
                await_dependencies=dependencies,
                await_received=received_all,
            )
            if unmet:
                deadlocked[node_id] = unmet
            else:
                resolved.append(node_id)

        return SuspendedNodeClassification(deadlocked=deadlocked, resolved=resolved)

