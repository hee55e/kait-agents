"""Branch result collection helpers for MergeNodeExecutor."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ...execution.context_keys import PARALLEL_RESULTS, PENDING_MERGE
from ...execution.context_types import PendingMergeInfo

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext


def collect_branch_results(
    ctx: "ExecutionContext",
    merge_node_id: str,
    branch_names: list[str],
    *,
    logger: logging.Logger,
) -> dict[str, Any]:
    """Collect merge inputs from await/parallel/pending/fallback sources."""
    results: dict[str, Any] = {}

    _collect_from_await_received(ctx, merge_node_id, results, logger=logger)
    _collect_from_parallel_results(ctx, branch_names, results, logger=logger)
    _collect_from_pending_merge(ctx, merge_node_id, branch_names, results)

    if not results:
        _collect_from_node_outputs_fallback(ctx, merge_node_id, branch_names, results)

    return results


def _collect_from_await_received(
    ctx: "ExecutionContext",
    merge_node_id: str,
    results: dict[str, Any],
    *,
    logger: logging.Logger,
) -> None:
    if merge_node_id not in ctx.await_received:
        return

    received_for_node = ctx.await_received[merge_node_id]
    logger.debug(
        "[MergeNode] Found AWAIT_RECEIVED for node %s: %s",
        merge_node_id,
        list(received_for_node.keys()),
    )
    for key, value in received_for_node.items():
        results[key] = value


def _collect_from_parallel_results(
    ctx: "ExecutionContext",
    branch_names: list[str],
    results: dict[str, Any],
    *,
    logger: logging.Logger,
) -> None:
    parallel_results = ctx.get_cache(PARALLEL_RESULTS, {})
    if not parallel_results:
        return

    logger.debug("[MergeNode] Found _parallel_results: %s", list(parallel_results.keys()))
    for key, value in parallel_results.items():
        mapped = _map_parallel_key(key, value, branch_names)
        results[mapped[0]] = mapped[1]


def _map_parallel_key(key: Any, value: Any, branch_names: list[str]) -> tuple[Any, Any]:
    if not branch_names:
        return key, value

    if isinstance(key, str) and key.isdigit():
        index = int(key)
        if index < len(branch_names):
            return branch_names[index], value
    return key, value


def _collect_from_pending_merge(
    ctx: "ExecutionContext",
    merge_node_id: str,
    branch_names: list[str],
    results: dict[str, Any],
) -> None:
    pending_merge: PendingMergeInfo = ctx.get_cache(PENDING_MERGE, {})
    if pending_merge.get("target") != merge_node_id:
        return

    source_nodes = pending_merge.get("sources", [])
    node_outputs = ctx.get_node_outputs()
    for index, source_node_id in enumerate(source_nodes):
        if source_node_id not in node_outputs:
            continue
        if branch_names and index < len(branch_names):
            key = branch_names[index]
        else:
            key = source_node_id
        results[key] = node_outputs[source_node_id]


def _collect_from_node_outputs_fallback(
    ctx: "ExecutionContext",
    merge_node_id: str,
    branch_names: list[str],
    results: dict[str, Any],
) -> None:
    node_outputs = ctx.get_node_outputs()
    for node_id, output in node_outputs.items():
        if node_id == merge_node_id:
            continue
        key = _resolve_branch_key_from_node_id(node_id=node_id, branch_names=branch_names)
        results[key] = output


def _resolve_branch_key_from_node_id(node_id: str, branch_names: list[str]) -> str:
    if not branch_names:
        return node_id

    lowered_node_id = node_id.lower()
    for branch_name in branch_names:
        if branch_name.lower() in lowered_node_id:
            return branch_name
    return node_id
