"""Graph execution initialization helpers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.config import Config
from kait_os_main.core.execution.external_input_boundary import (
    seed_derived_run_cache_external_input_seen,
)
from kait_os_main.core.orchestration.graph.edges.field_spec import resolve_field
from kait_os_main.core.orchestration.graph.edges.target_resolution import (
    coerce_target_values,
    extract_target_id,
    normalize_edge_type,
    resolve_single_target,
)
from kait_os_main.core.orchestration.graph.contracts import find_disallowed_graph_contract_issues

from ..edges.manager import EdgeManager
from ..execution_context import ExecutionContext
from .context_keys import NODE_OUTPUTS

if TYPE_CHECKING:  # pragma: no cover - type helpers
    from ..analyzer import GraphAnalyzer

logger = logging.getLogger(__name__)


class ExecutionInitializer:
    """Builds the execution context and supporting structures."""

    @staticmethod
    def resolve_execution_path_metadata(
        *,
        pipeline_graph: dict[str, Any],
        processor_map: dict[str, Any],
        input_type: str,
        start_node_id: str | None = None,
    ) -> dict[str, Any] | None:
        nodes = pipeline_graph.get("nodes", {}) or {}

        from ..analyzer import GraphAnalyzer

        analyzer = GraphAnalyzer(pipeline_graph, processor_map)
        resolved_start = start_node_id or analyzer.find_entry_node(input_type)
        if start_node_id and start_node_id not in nodes:
            logger.warning(
                "[GraphExecutor] Provided start_node_id '%s' not found; falling back to entry node",
                start_node_id,
            )
            resolved_start = analyzer.find_entry_node(input_type)

        if not resolved_start:
            return None

        return {
            "analyzer": analyzer,
            "resolved_start": resolved_start,
            "total_steps": analyzer.count_processors_in_path(resolved_start),
            "processor_names": analyzer.get_processors_in_path(resolved_start),
        }

    @staticmethod
    async def initialize(
        *,
        pipeline_graph: dict[str, any],
        processor_map: dict[str, any],
        initial_input,
        context_builder,
        session_id: str,
        ai_instance_id: UUID,
        input_type: str,
        attachments: list | None,
        run_cache: dict | None,
        world_session_id: UUID | None,
        user_id: str | None,
        start_node_id: str | None = None,
        filter_params: dict | None = None,
        request_input_data: dict[str, Any] | None = None,
        user: any | None = None,  # ✅ User 객체
        execution_log_service: any | None = None,  # ✅ ExecutionLogService
        execution_id: str | None = None,
        path_metadata: dict[str, Any] | None = None,
    ) -> tuple[
        ExecutionContext,
        EdgeManager,
        dict[str, int],
        dict[str, set],
        str,
        GraphAnalyzer,
    ]:
        disallowed_issues = find_disallowed_graph_contract_issues(pipeline_graph)
        if disallowed_issues:
            raise ValueError("Graph contract violation: " + "; ".join(disallowed_issues))

        nodes = pipeline_graph.get("nodes", {}) or {}
        turn_id = None
        if isinstance(request_input_data, dict):
            raw_turn_id = request_input_data.get("turn_id")
            if isinstance(raw_turn_id, str):
                normalized_turn_id = raw_turn_id.strip()
                if normalized_turn_id:
                    turn_id = normalized_turn_id

        # Derived work (ai_network / subagent) builds a fresh run_cache. Carry the
        # external-input boundary across that derivation so a child run cannot
        # start clean after its parent observed untrusted sources. A non-derived
        # run with no evidence is left untouched (no false positives).
        effective_run_cache = run_cache if run_cache is not None else {}
        if isinstance(effective_run_cache, dict):
            seed_derived_run_cache_external_input_seen(
                effective_run_cache,
                execution_input=request_input_data,
            )

        ctx = ExecutionContext(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            input_type=input_type,
            user_id=user_id,
            execution_id=execution_id,
            turn_id=turn_id,
            user=user,  # ✅ User 객체 전달
            execution_log_service=execution_log_service,  # ✅ ExecutionLogService 전달
            current_input=initial_input,
            initial_input=initial_input,
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            attachments=attachments,
            run_cache=effective_run_cache,
            max_steps=Config.PIPELINE_MAX_STEPS,
            world_session_id=world_session_id,
            filter_params=filter_params,
            request_input_data=request_input_data,
        )

        # ✅ 중앙화된 _node_outputs 초기화 (개별 노드에서 중복 초기화 방지)
        ctx.ensure_cache_dict(NODE_OUTPUTS)

        session_uuid = None
        if session_id:
            try:
                session_uuid = UUID(str(session_id)) if not isinstance(session_id, UUID) else session_id
            except (ValueError, AttributeError):
                logger.warning(
                    "[Initializer] session_id '%s' is not a valid UUID, using string as-is or None", session_id
                )
                session_uuid = None

        ctx.base_context = await context_builder.build_base_context(
            ai_instance_id=ai_instance_id,
            session_id=session_uuid or session_id,
            user_id=user_id,
            input_type=input_type,
            attachments=attachments,
        )

        edge_manager = EdgeManager(pipeline_graph)
        issues = edge_manager.validate_graph()
        if issues:
            logger.warning("[GraphExecutor] Edge validation issues: %s", issues)

        incoming_counts: dict[str, int] = {node_id: 0 for node_id in nodes.keys()}
        incoming_sources: dict[str, set] = {node_id: set() for node_id in nodes.keys()}
        edges = pipeline_graph.get("edges", []) or []

        for edge in edges:
            edge_type = normalize_edge_type(edge.get("type", EdgeType.LINEAR.value))
            data = edge.get("data") or {}
            if not isinstance(data, dict):
                data = {}
            source_id = edge.get("source")

            def _register(target: str | None) -> None:
                if target in incoming_counts:
                    incoming_counts[target] += 1
                    if source_id:
                        incoming_sources[target].add(source_id)

            if edge_type == EdgeType.PARALLEL.value:
                raw_targets = resolve_field(edge, data, EdgeType.PARALLEL.value, "targets")
                for target in coerce_target_values(raw_targets):
                    _register(extract_target_id(target))
            elif edge_type == EdgeType.CONDITIONAL.value:
                conditions = resolve_field(edge, data, EdgeType.CONDITIONAL.value, "conditions")
                for condition in coerce_target_values(conditions, expand_dict_values=False):
                    _register(extract_target_id(condition))
            elif edge_type == EdgeType.SELECTIVE.value:
                options = resolve_field(edge, data, EdgeType.SELECTIVE.value, "targets")
                option_values = (
                    options.values()
                    if isinstance(options, dict)
                    else coerce_target_values(options, expand_dict_values=False)
                )
                for option_target in option_values:
                    _register(extract_target_id(option_target))
            else:
                _register(resolve_single_target(edge, data, edge_type))

        path_metadata = path_metadata or ExecutionInitializer.resolve_execution_path_metadata(
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            input_type=input_type,
            start_node_id=start_node_id,
        )

        from ..analyzer import GraphAnalyzer

        analyzer = path_metadata["analyzer"] if path_metadata is not None else GraphAnalyzer(pipeline_graph, processor_map)
        resolved_start = (
            path_metadata["resolved_start"]
            if path_metadata is not None
            else start_node_id or analyzer.find_entry_node(input_type)
        )
        if path_metadata is None and start_node_id and start_node_id not in nodes:
            logger.warning(
                "[GraphExecutor] Provided start_node_id '%s' not found; falling back to entry node",
                start_node_id,
            )
            resolved_start = analyzer.find_entry_node(input_type)

        if not resolved_start:
            raise ValueError(f"입력 타입 '{input_type}'에 대한 경로를 찾을 수 없습니다.")

        ctx.current_node_id = resolved_start
        ctx.total_steps = (
            int(path_metadata["total_steps"])
            if path_metadata is not None
            else analyzer.count_processors_in_path(resolved_start)
        )
        ctx.processor_names = (
            list(path_metadata["processor_names"])
            if path_metadata is not None
            else analyzer.get_processors_in_path(resolved_start)
        )

        logger.info(
            "[GraphExecutor] Processors in execution path: %s, names: %s",
            ctx.total_steps,
            ctx.processor_names,
        )

        return (
            ctx,
            edge_manager,
            incoming_counts,
            incoming_sources,
            resolved_start,
            analyzer,
        )
