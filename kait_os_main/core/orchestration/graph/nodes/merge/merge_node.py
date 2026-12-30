"""
Merge Node Executor - 병렬 브랜치 동기화 및 결과 집계 노드

병렬 실행된 여러 브랜치의 결과를 수집하고 통합합니다.
모든 incoming 엣지의 결과가 도착할 때까지 대기합니다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.segment import create_segment
from kait_os_main.core.config import Config

from ...events import event as evt
from ...internal_events import build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ..validation import build_config_error_events, format_validation_errors
from .merge_node_collection import collect_branch_results
from .merge_node_strategy import describe_merge_mode, merge_branch_results

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def _validate_merge_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Merge 노드 config를 검증합니다."""
    from kait_os_main.schemas.node_configs import MergeNodeConfig

    try:
        validated = MergeNodeConfig(**config)
        return validated.model_dump(), None
    except ValidationError as e:
        return None, f"Merge 노드 설정 오류: {format_validation_errors(e)}"
    except Exception as e:
        return None, f"Merge 노드 검증 중 오류: {str(e)}"


class MergeNodeExecutor(NodeExecutor):
    """
    Merge Node Executor - 병렬 브랜치 결과 집계.

    config 구조:
    {
        # mode 계약 (신규)
        "mode": "strategy" | "append" | "combine" | "choose_branch",
        "combine_by": "position" | "fields" | "all",
        "match_fields": ["id"],
        "choose_branch": "right",
        # deprecated 계약 (하위호환)
        "merge_strategy": "dict" | "list" | "concat" | "first" | "custom",
        "separator": "\\n---\\n",
        "custom_code": "def merge(branches): return {...}",
    }
    """

    HANDLED_TYPES = {NodeType.MERGE}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """merge_node 타입 처리"""
        return resolve_node_type(node_data) == NodeType.MERGE

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """Merge 노드 실행."""
        node_name = self.resolve_node_name(node_data, f"Merge_{node_id}")
        raw_config = node_data.get("config", {})

        validated_config, validation_error = _validate_merge_node_config(raw_config)
        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[MergeNode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        merge_mode = validated_config.get("mode", "strategy")
        combine_by = validated_config.get("combine_by", "position")
        merge_strategy = validated_config["merge_strategy"]
        branch_names = validated_config.get("branch_names", [])
        merge_label = self._describe_merge_mode(merge_mode, merge_strategy, combine_by)

        logger.info(
            "[MergeNode] Step %s: Merge Node '%s' (mode=%s, strategy=%s, combine_by=%s)",
            step,
            node_id,
            merge_mode,
            merge_strategy,
            combine_by,
        )
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"Merge: {merge_label}",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type=NodeType.MERGE.value,
            sequence=ctx.next_sequence(),
        )

        start_time = time.perf_counter()
        try:
            branch_results = self._collect_branch_results(ctx, node_id, branch_names)
            if not branch_results:
                logger.warning("[MergeNode] No branch results found for node %s", node_id)
                merged_result = ctx.current_input
            else:
                yield evt.branches_received(
                    node_id=node_id,
                    branch_count=len(branch_results),
                    branches=list(branch_results.keys()),
                )
                merged_result = self._merge_results(branch_results, validated_config)

            execution_time_ms = (time.perf_counter() - start_time) * 1000
            async for event in self._emit_success_events(
                node_id=node_id,
                node_name=node_name,
                step=step,
                ctx=ctx,
                validated_config=validated_config,
                branch_results=branch_results,
                merged_result=merged_result,
                merge_mode=merge_mode,
                merge_strategy=merge_strategy,
                combine_by=combine_by,
                execution_time_ms=execution_time_ms,
            ):
                yield event
        except Exception as e:
            async for event in self._emit_error_events(node_id=node_id, node_name=node_name, step=step, error=e):
                yield event

    async def _emit_success_events(
        self,
        *,
        node_id: str,
        node_name: str,
        step: int,
        ctx: "ExecutionContext",
        validated_config: dict[str, Any],
        branch_results: dict[str, Any],
        merged_result: Any,
        merge_mode: str,
        merge_strategy: str,
        combine_by: str,
        execution_time_ms: float,
    ) -> AsyncGenerator[Any, None]:
        metadata = self._build_merge_metadata(merge_mode, merge_strategy, combine_by, branch_results)

        await ctx.set_node_output(node_id, merged_result)
        await ctx.add_log(
            {
                "type": "merge_output",
                "node_name": node_name,
                "merge_mode": merge_mode,
                "merge_strategy": merge_strategy,
                "combine_by": combine_by,
                "branch_count": len(branch_results),
                "output": self.safe_truncate(merged_result, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "is_user_message": False,
            }
        )

        segment = create_segment(
            segment_type="merge_result",
            content=self.safe_truncate(merged_result, Config.PIPELINE_MAX_OUTPUT_STORAGE),
            persist=self._resolve_segment_persist(validated_config),
            stream=True,
            step=step,
            node_id=node_id,
            processor_name=node_name,
            merge_mode=merge_mode,
            merge_strategy=merge_strategy,
            combine_by=combine_by,
            branch_count=len(branch_results),
            branches=list(branch_results.keys()),
            group_id=ctx.parallel_group_id,
        )
        await ctx.add_output_segment(segment)

        await ctx.add_executed_processor(
            {
                "processor_name": node_name,
                "processor_id": f"merge_{node_id}",
                "step": step,
                "output": merged_result,
                "metadata": {"node_type": NodeType.MERGE.value, **metadata},
                "config": validated_config,
            }
        )

        yield evt.processor_output(
            step=step,
            output=self.safe_truncate(merged_result, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
            processor_name=node_name,
            node_id=node_id,
        )
        yield evt.processor_complete(
            step=step,
            processor_name=node_name,
            execution_time_ms=execution_time_ms,
            node_id=node_id,
        )
        yield build_output_update(merged_result, metadata={"node_name": node_name, **metadata})

    async def _emit_error_events(
        self,
        *,
        node_id: str,
        node_name: str,
        step: int,
        error: Exception,
    ) -> AsyncGenerator[Any, None]:
        error_msg = f"Merge error: {str(error)}"
        logger.error("[MergeNode] %s: %s", node_id, error_msg)
        yield evt.processor_error(step=step, error=error_msg, processor_name=node_name)
        yield build_output_update(f"Merge 오류: {error_msg}")

    def _collect_branch_results(
        self,
        ctx: "ExecutionContext",
        merge_node_id: str,
        branch_names: list[str],
    ) -> dict[str, Any]:
        """
        병렬 브랜치 결과 수집.

        수집 순서:
        1. AWAIT_RECEIVED (await logic이 사용됨)
        2. execution_context cache에서 _parallel_results (ParallelExecutor가 설정)
        3. execution_context cache의 _node_outputs에서 incoming 노드들의 출력
        """
        return collect_branch_results(ctx, merge_node_id, branch_names, logger=logger)

    def _merge_results(
        self,
        branch_results: dict[str, Any],
        config: dict[str, Any],
    ) -> Any:
        """mode + deprecated 전략 계약을 통합 처리."""
        return merge_branch_results(branch_results, config, logger=logger)

    def _describe_merge_mode(self, mode: str, strategy: str, combine_by: str) -> str:
        return describe_merge_mode(mode, strategy, combine_by)

    @staticmethod
    def _build_merge_metadata(
        merge_mode: str,
        merge_strategy: str,
        combine_by: str,
        branch_results: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "merge_mode": merge_mode,
            "merge_strategy": merge_strategy,
            "combine_by": combine_by,
            "branch_count": len(branch_results),
            "branches": list(branch_results.keys()),
        }

    @staticmethod
    def _resolve_segment_persist(validated_config: dict[str, Any]) -> bool:
        segment_persist = validated_config.get("content")
        if segment_persist is None:
            segment_persist = validated_config.get("persist", False)
        return bool(segment_persist)
