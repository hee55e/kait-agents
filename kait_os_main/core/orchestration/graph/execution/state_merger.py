import copy
import logging
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)

from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES
from kait_os_main.core.execution.external_input_boundary import propagate_external_input_seen
from ..execution_context import ExecutionContext
from .context_keys import (
    AWAIT_DEPENDENCIES,
    AWAIT_READY_QUEUE,
    AWAIT_RECEIVED,
    PARALLEL_RESULTS,
    PENDING_MERGE,
)
from .context_types import BranchResult, BranchStatus, PendingMergeInfo
from .merge_wait_contract import MergeWaitStateMachineContract
from .traversal_state import TraversalState

logger = logging.getLogger(__name__)


class StateMerger:
    """Helper class to merge state from parallel branches back to main context."""

    @staticmethod
    def fork_branch(parent: ExecutionContext) -> ExecutionContext:
        """Clone branch data, not the parent's pending one-use capabilities."""
        branch = parent.copy()
        for key in (APPROVED_ACTIONS, APPROVED_TOOL_NAMES, '_approved_shell_policy_fingerprints',
                    '_active_exact_action_approval', '_observed_ephemeral_browser_sessions'):
            branch.run_cache.pop(key, None)
        return branch

    @staticmethod
    def rejoin_boundary(parent: ExecutionContext, child: ExecutionContext) -> None:
        # Branch output can be consumed by the next processor. Only fold in the
        # restriction; importing arbitrary cache entries also imports approvals.
        propagate_external_input_seen(getattr(child, 'run_cache', None), getattr(parent, 'run_cache', None))

    @staticmethod
    def branch_contributes(branch_result: BranchResult | None) -> bool:
        if not branch_result:
            return False
        eligible = branch_result.get("status") in {BranchStatus.COMPLETED, BranchStatus.SUSPENDED}
        if "selected" in branch_result:
            return eligible and bool(branch_result.get("selected"))
        return eligible

    @staticmethod
    def _merge_branch_current_metadata(
        main_metadata: dict[str, Any] | None,
        branch_metadata: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(branch_metadata, dict) or not branch_metadata:
            return main_metadata
        if not isinstance(main_metadata, dict) or not main_metadata:
            return copy.deepcopy(branch_metadata)

        main_segments = materialize_cognitive_segments_from_metadata(main_metadata)
        branch_segments = materialize_cognitive_segments_from_metadata(branch_metadata)
        merged = ExecutionContext.deep_merge_dicts(
            copy.deepcopy(main_metadata),
            copy.deepcopy(branch_metadata),
        )

        if main_segments or branch_segments:
            combined_segments = materialize_cognitive_segments_from_metadata(
                {"cognitiveSegments": [*main_segments, *branch_segments]}
            )
            if combined_segments:
                merged = with_materialized_cognitive_segments(
                    merged,
                    log_entries=[
                        {
                            "event": "parallel_branch_metadata_merge",
                            "segments": combined_segments,
                        }
                    ],
                    fallback_segments=combined_segments,
                )
                merged["cognitiveSegments"] = combined_segments

        return merged

    @staticmethod
    def merge_parallel_branches(
        main_ctx: ExecutionContext,
        state: TraversalState,
        branch_results: list[tuple[str, ExecutionContext | None, BranchResult]],
        base_exec_len: int,
        base_log_len: int,
    ) -> tuple[list[tuple[str, Any]], set[str], set[str]]:
        """
        Merge results from parallel branches into the main execution context.

        Args:
            main_ctx: The main execution context to update.
            state: The traversal state to update (executed_nodes, await_ready_queue).
            branch_results: List of (target_node, branch_ctx, result) from ParallelExecutor.
            base_exec_len: Length of executed_processors before parallel execution.
            base_log_len: Length of accumulated_logs before parallel execution.

        Returns:
            Tuple of (merged_pairs, detected_merge_targets, newly_executed_nodes)
        """
        merged_pairs: list[tuple[str, Any]] = []
        detected_merge_targets: set[str] = set()
        newly_executed_nodes: set[str] = set()
        max_step = main_ctx.current_step

        for target_node, branch_ctx, branch_result in branch_results:
            status = branch_result.get("status") if branch_result else None
            if not StateMerger.branch_contributes(branch_result):
                logger.info(
                    "[StateMerger] Parallel branch '%s' retained for lifecycle evidence only (status=%s)",
                    target_node,
                    status,
                )
                continue

            # ✅ Common: Collect ready nodes from sub-branches (Parallel Execution)
            if branch_result and "ready_nodes" in branch_result:
                new_nodes = branch_result["ready_nodes"]
                if new_nodes:
                    logger.info("[StateMerger] Collected ready nodes from branch '%s': %s", target_node, new_nodes)
                    state.add_ready_nodes(new_nodes)

            # ✅ NEW: Pull ready nodes & await status from branch run_cache to ensure absolute sync
            if branch_ctx:
                # AWAIT_READY_QUEUE 동기화
                StateMerger.rejoin_boundary(main_ctx, branch_ctx)
                cache_ready = branch_ctx.get_cache(AWAIT_READY_QUEUE)
                if cache_ready:
                    state.add_ready_nodes(cache_ready)

                # AWAIT_RECEIVED 동기화 (Explicit State)
                main_ctx.merge_await_state(branch_ctx)

                # 병렬 브랜치 병합 직후 await 충족 여부를 즉시 재평가한다.
                # (브랜치별로 1/N만 기록된 상태가 부모에서 합쳐져 N/N이 되는 케이스)
                # Awe wait, branch_ctx.await_received might be empty if not populated?
                # Assuming branch_ctx is fully populated via ExecutionContext refactor.
                
                # Check candidate nodes from branch's await_received
                candidate_nodes = branch_ctx.await_received.keys()
                
                ready_from_sync = MergeWaitStateMachineContract.collect_ready_nodes(
                    await_dependencies=main_ctx.get_await_dependencies_dict(),
                    await_received=main_ctx.await_received,
                    executed_nodes=state.executed_nodes,
                    ready_queue=state.await_ready_queue,
                    candidate_nodes=candidate_nodes,
                )

                if ready_from_sync:
                    state.add_ready_nodes(ready_from_sync)

            # ✅ Handle SUSPENDED branches
            if status == BranchStatus.SUSPENDED:
                logger.info(
                    "[StateMerger] Parallel branch '%s' SUSPENDED - awaiting: %s. Merging partial results.",
                    target_node,
                    branch_result.get("awaiting_sources", []),
                )

            if branch_ctx is None:
                continue

            executed_node_ids = branch_result.get("executed_node_ids", [])
            branch_outputs = branch_result.get("node_outputs", {})
            if isinstance(executed_node_ids, list) and isinstance(branch_outputs, dict):
                main_outputs = main_ctx.ensure_node_outputs()
                for node_id in executed_node_ids:
                    if not isinstance(node_id, str):
                        continue
                    if node_id not in state.executed_nodes:
                        newly_executed_nodes.add(node_id)
                    state.mark_executed(node_id)
                    main_outputs[node_id] = branch_outputs.get(node_id)

            pending_merge_target = getattr(branch_ctx, "_pending_merge_target", None)
            if pending_merge_target:
                detected_merge_targets.add(pending_merge_target)
                branch_ctx._pending_merge_target = None

            # Output materialization is owned by BranchResult, not copied parent input.
            if status == BranchStatus.COMPLETED and branch_result.get("output") is not None:
                merged_pairs.append((target_node, branch_result.get("output")))

            if len(branch_ctx.executed_processors) > base_exec_len:
                main_ctx.executed_processors.extend(branch_ctx.executed_processors[base_exec_len:])

            if len(branch_ctx.accumulated_logs) > base_log_len:
                main_ctx.accumulated_logs.extend(branch_ctx.accumulated_logs[base_log_len:])

            if branch_ctx.current_metadata:
                main_ctx.current_metadata = StateMerger._merge_branch_current_metadata(
                    main_ctx.current_metadata,
                    branch_ctx.current_metadata,
                )

            max_step = max(max_step, branch_ctx.current_step)

            # Debug Logging for Merge
            new_logs_count = len(branch_ctx.accumulated_logs) - base_log_len
            new_exec_count = len(branch_ctx.executed_processors) - base_exec_len
            
            logger.debug(
                "   ➕ [Merge Branch '%s'] Executed Processors: +%d, Logs: +%d. Status: %s",
                target_node,
                new_exec_count,
                new_logs_count,
                status
            )

        main_ctx.current_step = max_step
        return merged_pairs, detected_merge_targets, newly_executed_nodes

    @staticmethod
    def prepare_merge_node(
        main_ctx: ExecutionContext,
        merged_pairs: list[tuple[str, Any]],
        merge_node: str | None,
        detected_merge_targets: set[str],
    ) -> str | None:
        """
        Set up run_cache state for the MergeNode (PARALLEL_RESULTS, PENDING_MERGE).
        Returns the confirmed merge_node (or None).
        """
        # Auto-detect single merge target if not specified
        if merge_node is None and len(detected_merge_targets) == 1:
            merge_node = detected_merge_targets.pop()

        if merged_pairs:
            # _parallel_results: {node_id: output}
            parallel_results = {}
            source_nodes = []
            
            for target_node, output in merged_pairs:
                if target_node in parallel_results:
                    # ✅ Handle Duplicate Nodes: Convert to list on collision
                    existing = parallel_results[target_node]
                    if isinstance(existing, list) and not isinstance(output, list):
                        # Heuristic: If existing is list, append. 
                        # Only risk is if the output itself WAS a list.
                        # But standard node output is usually str/dict.
                        existing.append(output)
                    else:
                        # First collision: Create list
                        parallel_results[target_node] = [existing, output]
                    
                    logger.debug(
                        "[StateMerger] Duplicate parallel target '%s' detected. Converted result to list.", 
                        target_node
                    )
                else:
                    parallel_results[target_node] = output
                
                source_nodes.append(target_node)

            main_ctx.set_cache(PARALLEL_RESULTS, parallel_results)
            logger.debug("[StateMerger] Set parallel_results for MergeNode: %s", list(parallel_results.keys()))

            # _pending_merge: Info for MergeNode about expected sources
            if merge_node:
                pending_merge: PendingMergeInfo = {
                    "target": merge_node,
                    "sources": source_nodes,
                }
                main_ctx.set_cache(PENDING_MERGE, pending_merge)
                logger.debug("[StateMerger] Set pending_merge: target=%s, sources=%s", merge_node, source_nodes)

        return merge_node
