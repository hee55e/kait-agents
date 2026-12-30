"""
Sub-Graph Node Executor - 다른 파이프라인을 하위 그래프로 실행

저장된 AI Instance의 파이프라인을 현재 그래프 내에서
단일 노드처럼 실행합니다. 모듈화와 재사용성을 높입니다.

사용 사례:
- 공통 로직을 별도 파이프라인으로 분리
- 조건부로 다른 파이프라인 호출
- 재귀적 파이프라인 구성
"""

import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from kait_os_main.core.common.uuid_utils import resolve_user_uuid
from kait_os_main.core.config import Config

from ...events import EventType, ExecutionEvent
from ...events import event as evt
from ...execution.context_keys import NODE_OUTPUTS, SUBGRAPH_DEPTH
from ...internal_events import build_output_update
from ...loader import GraphLoader
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ..validation import build_config_error_events, format_validation_errors

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class SubGraphChildTerminalError(RuntimeError):
    """Typed internal failure raised when a child graph lacks a successful terminal."""

    def __init__(self, terminal_type: EventType | str, detail: str) -> None:
        terminal_name = terminal_type.value if isinstance(terminal_type, EventType) else str(terminal_type)
        self.terminal_type = terminal_name
        self.detail = detail
        if terminal_name == EventType.ERROR.value:
            message = f"SubGraph child execution failed: {detail}"
        elif terminal_name == EventType.PIPELINE_INTERRUPTED.value:
            message = f"SubGraph child execution interrupted: {detail}"
        else:
            message = f"SubGraph child execution {detail}"
        super().__init__(message)


def _validate_subgraph_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """
    SubGraph 노드 config를 검증합니다.

    Returns:
        (validated_config, error_message)
        성공 시: (validated_config_dict, None)
        실패 시: (None, error_message)
    """
    from kait_os_main.schemas.node_configs import SubGraphNodeConfig

    try:
        validated = SubGraphNodeConfig(**config)
        return validated.model_dump(), None

    except ValidationError as e:
        return None, f"SubGraph 노드 설정 오류: {format_validation_errors(e)}"
    except Exception as e:
        return None, f"SubGraph 노드 검증 중 오류: {str(e)}"


class SubGraphNodeExecutor(NodeExecutor):
    """
    Sub-Graph Node Executor - 하위 파이프라인 실행

    config 구조:
    {
        "target_pipeline_id": "uuid-of-ai-instance",
        "input_mapping": {"param1": "${input.field}"},
        "output_field": "result",  # 서브그래프 출력에서 추출할 필드 (선택적)
        "max_depth": 3,  # 재귀 깊이 제한
        "inherit_context": true  # 컨텍스트 상속 여부
    }
    """

    # 재귀 깊이 제한
    MAX_RECURSION_DEPTH = 5
    HANDLED_TYPES = {NodeType.SUBGRAPH}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """subgraph_node 타입 처리"""
        return resolve_node_type(node_data) == NodeType.SUBGRAPH

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        Sub-Graph 노드 실행
        """
        node_name = self.resolve_node_name(node_data, f"SubGraph_{node_id}")
        raw_config = node_data.get("config", {})

        # ✅ Config 검증 (Pydantic)
        validated_config, validation_error = _validate_subgraph_node_config(raw_config)

        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[SubGraphNode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        # 검증된 설정에서 값 추출
        target_pipeline_id = validated_config["target_pipeline_id"]

        # Expression 해석 컨텍스트
        resolver_context = self.build_resolver_context(ctx, step)

        input_mapping = ExpressionResolver.resolve(validated_config.get("input_mapping", {}), resolver_context)
        output_field = validated_config.get("output_field")
        max_depth = validated_config.get("max_depth", self.MAX_RECURSION_DEPTH)
        inherit_context = validated_config.get("inherit_context", True)

        # 재귀 깊이 체크
        current_depth = ctx.get_cache(SUBGRAPH_DEPTH, 0)
        if current_depth >= max_depth:
            error_msg = f"Maximum subgraph recursion depth ({max_depth}) exceeded"
            logger.error("[SubGraphNode] %s", error_msg)
            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
            )
            yield build_output_update(f"SubGraph 오류: {error_msg}")
            return

        logger.info(
            "[SubGraphNode] Step %s: SubGraph Node '%s' -> Pipeline '%s' (depth=%s)",
            step,
            node_id,
            target_pipeline_id,
            current_depth + 1,
        )

        # 시작 이벤트
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"SubGraph: {target_pipeline_id}",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type="subgraph",
            sequence=ctx.next_sequence(),
        )

        # 서브그래프 시작 이벤트
        yield evt.subgraph_start(
            node_id=node_id,
            target_pipeline_id=target_pipeline_id,
            depth=current_depth + 1,
            input_preview=str(ctx.current_input)[:200],
        )

        start_time = time.perf_counter()

        try:
            # 서브그래프 입력 준비
            subgraph_input = self._prepare_subgraph_input(ctx.current_input, input_mapping)

            # 서브그래프 실행
            result = await self._execute_subgraph(
                target_pipeline_id=target_pipeline_id,
                initial_input=subgraph_input,
                ctx=ctx,
                current_depth=current_depth,
                inherit_context=inherit_context,
                **kwargs,
            )

            # 출력 필드 추출
            if output_field and isinstance(result, dict):
                result = result.get(output_field, result)

            execution_time_ms = (time.perf_counter() - start_time) * 1000

            # 결과 저장
            await ctx.set_node_output(node_id, result)

            # 로깅 (safe_truncate는 NodeExecutor 기본 클래스에서 상속)
            subgraph_log = {
                "type": "subgraph_output",
                "node_name": node_name,
                "target_pipeline_id": target_pipeline_id,
                "depth": current_depth + 1,
                "output": self.safe_truncate(result, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "is_user_message": False,
            }
            await ctx.add_log(subgraph_log)

            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"subgraph_{node_id}",
                    "step": step,
                    "output": self.safe_truncate(result, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                    "metadata": {
                        "node_type": "subgraph",
                        "target_pipeline_id": target_pipeline_id,
                        "depth": current_depth + 1,
                        "execution_time_ms": execution_time_ms,
                    },
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            # 서브그래프 완료 이벤트
            yield evt.subgraph_complete(
                node_id=node_id,
                target_pipeline_id=target_pipeline_id,
                depth=current_depth + 1,
                execution_time_ms=execution_time_ms,
            )

            # 출력 이벤트
            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(result, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                processor_name=node_name,
                node_id=node_id,
            )

            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                execution_time_ms=execution_time_ms,
                node_id=node_id,
            )

            yield build_output_update(
                result,
                metadata={
                    "node_name": node_name,
                    "target_pipeline_id": target_pipeline_id,
                },
            )

        except Exception as e:
            import traceback as tb

            tb_str = tb.format_exc()
            error_msg = f"SubGraph execution error: {str(e)}"
            logger.error("[SubGraphNode] %s: %s", node_id, error_msg)
            logger.error("[SubGraphNode] Full traceback:\n%s", tb_str)

            yield evt.subgraph_error(
                node_id=node_id,
                target_pipeline_id=target_pipeline_id,
                error=str(e),
                traceback=tb_str,
            )

            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
                node_id=node_id,
                error_type=type(e).__name__,
                traceback=tb_str,
                processor_type="subgraph",
            )
            yield build_output_update(f"SubGraph 오류: {error_msg}")

    def _prepare_subgraph_input(
        self,
        current_input: Any,
        input_mapping: dict[str, Any],
    ) -> Any:
        """
        서브그래프 입력 준비

        input_mapping이 있으면 매핑된 값 사용,
        없으면 current_input 그대로 전달
        """
        if input_mapping:
            return input_mapping
        return current_input

    async def _execute_subgraph(
        self,
        target_pipeline_id: str,
        initial_input: Any,
        ctx: "ExecutionContext",
        current_depth: int,
        inherit_context: bool,
        **kwargs: Any,
    ) -> Any:
        """
        서브그래프 실행

        GraphExecutor를 재귀적으로 호출하여 서브그래프 실행
        """
        db = kwargs.get("db")
        unit_of_work = kwargs.get("unit_of_work")
        context_builder = kwargs.get("context_builder")
        processor_runner = kwargs.get("processor_runner")
        execution_log_service = kwargs.get("execution_log_service")

        if db is None and unit_of_work is None:
            raise ValueError("Database session or unit_of_work required for SubGraph execution")

        if not context_builder:
            raise ValueError("context_builder required for SubGraph execution")

        # AI Instance 로드
        from kait_os_main.crud.ai import crud_cognitive_architecture

        try:
            ai_instance_uuid = UUID(target_pipeline_id)
        except ValueError:
            raise ValueError(f"Invalid target_pipeline_id format: {target_pipeline_id}") from None

        owner_user_id = resolve_user_uuid(ctx.user_id)
        if owner_user_id is None:
            raise ValueError("SubGraph execution requires a valid user identity")

        async def _load_subgraph(load_db):
            ai_instance = await crud_cognitive_architecture.get_ai_instance(
                db=load_db,
                ai_instance_id=ai_instance_uuid,
                user_id=owner_user_id,
            )
            if not ai_instance:
                # A foreign target and a nonexistent target are deliberately
                # indistinguishable. Possession of an AI UUID is not authority.
                raise ValueError("SubGraph target unavailable")

            pipeline_graph = ai_instance.cognitive_pipeline
            if not pipeline_graph:
                raise ValueError(f"AI Instance has no cognitive_pipeline: {target_pipeline_id}")

            processor_units = await crud_cognitive_architecture.get_processors_by_ai_instance(
                db=load_db,
                ai_instance_id=ai_instance_uuid,
                user_id=owner_user_id,
            )
            return pipeline_graph, processor_units

        if unit_of_work is None:
            raw_graph, processor_units = await _load_subgraph(db)
        else:
            async with unit_of_work.open("orchestration.subgraph_load") as load_db:
                raw_graph, processor_units = await _load_subgraph(load_db)

        pipeline_graph, processor_map, _capability_processors = GraphLoader().prepare_graph(
            raw_graph,
            processor_units,
            input_type=ctx.input_type,
            graph_seed=str(ai_instance_uuid),
        )
        if pipeline_graph is None:
            raise ValueError("SubGraph graph preparation failed")

        # 서브그래프용 run_cache 구성
        subgraph_run_cache = {}
        if inherit_context:
            # 노드 출력 상속
            subgraph_run_cache[NODE_OUTPUTS] = ctx.get_node_outputs().copy()
        subgraph_run_cache[SUBGRAPH_DEPTH] = current_depth + 1

        # GraphExecutor 임포트 및 실행
        from ...executor import GraphExecutor

        executor = GraphExecutor(
            db=None if unit_of_work is not None else db,
            unit_of_work=unit_of_work,
        )

        final_output = initial_input
        saw_pipeline_end = False

        async for event in executor.execute_graph(
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            initial_input=initial_input,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            session_id=ctx.session_id,
            ai_instance_id=ai_instance_uuid,
            input_type=ctx.input_type,
            attachments=ctx.attachments,
            run_cache=subgraph_run_cache,
            user_id=str(owner_user_id),
        ):
            # ExecutionEvent 객체인 경우 (정상 케이스)
            if isinstance(event, ExecutionEvent):
                if event.event_type == EventType.ERROR:
                    message = event.data.get("message", "unknown child error")
                    raise SubGraphChildTerminalError(EventType.ERROR, message)

                if event.event_type == EventType.PIPELINE_INTERRUPTED:
                    reason = event.data.get("reason", "interrupted")
                    raise SubGraphChildTerminalError(EventType.PIPELINE_INTERRUPTED, reason)

                # pipeline_end 이벤트에서 최종 출력 추출
                if event.event_type == EventType.PIPELINE_END:
                    saw_pipeline_end = True
                    final_output = event.data.get("final_response", initial_input)
                    logger.debug("[SubGraphNode] Captured final_output from PIPELINE_END: %s", type(final_output))

            # SSE 문자열인 경우 (레거시 호환)
            elif isinstance(event, str):
                try:
                    event_data = json.loads(event)
                except json.JSONDecodeError:
                    continue

                event_name = event_data.get("event")
                data = event_data.get("data", {})
                if event_name == "error":
                    message = data.get("message", "unknown child error")
                    raise SubGraphChildTerminalError(EventType.ERROR, message)
                if event_name == "pipeline_interrupted":
                    reason = data.get("reason", "interrupted")
                    raise SubGraphChildTerminalError(EventType.PIPELINE_INTERRUPTED, reason)
                if event_name == "pipeline_end":
                    saw_pipeline_end = True
                    final_output = data.get("final_response", initial_input)

        if not saw_pipeline_end:
            raise SubGraphChildTerminalError("missing_pipeline_end", "completed without authoritative PIPELINE_END")

        return final_output
