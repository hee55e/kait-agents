"""Graph-only tool node executor.

LLM Node와 동일한 패턴으로 ProcessorRouter를 통해 UTCP ProcessorType으로 라우팅.
이를 통해 TOOL_EVENT_CALL, TOOL_EVENT_RESULT 등 일관된 이벤트 스트리밍 제공.
"""

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from kait_os_main.core.common.enums import NodeType, ProcessorType
from kait_os_main.core.common.interrupts import InterruptInfo, apply_interrupt_defaults
from kait_os_main.core.config import Config
from kait_os_main.core.permissions.approval_policy import HITLInterrupt

from ...events import event as evt
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from ...internal_events import InternalEventType, build_interrupt_request, build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ..utcp_invocation import UTCPNodeInvocation
from ...execution.context_keys import ERROR
from ...execution.context_keys import PIPELINE_RUN_CACHE
from ..validation import build_config_error_events, format_validation_errors

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def _validate_tool_node_config(node_data: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """
    Tool 노드 설정을 검증합니다.

    Returns:
        (tool_name, tool_config, error_message)
        성공 시: (tool_name, tool_config, None)
        실패 시: (None, None, error_message)
    """
    from kait_os_main.schemas.node_configs import ToolNodeFullConfig

    # camelCase → snake_case 변환 (프론트엔드 호환)
    normalized_data = dict(node_data)
    if "toolName" in normalized_data and "tool_name" not in normalized_data:
        normalized_data["tool_name"] = normalized_data.pop("toolName")
    if "toolConfig" in normalized_data and "tool_config" not in normalized_data:
        normalized_data["tool_config"] = normalized_data.pop("toolConfig")

    # config 내부에서 tool_name/tool_args 추출 (Studio 호환)
    config = normalized_data.get("config") or {}
    if "tool_name" not in normalized_data and config.get("tool_name"):
        normalized_data["tool_name"] = config.get("tool_name")
    if "tool_config" not in normalized_data and config.get("tool_args"):
        normalized_data["tool_config"] = config.get("tool_args")
    elif "tool_config" not in normalized_data and config.get("tool_config"):
        normalized_data["tool_config"] = config.get("tool_config")

    try:
        # 전체 노드 데이터 검증
        validated = ToolNodeFullConfig(**normalized_data)
        return validated.tool_name, validated.tool_config or {}, None

    except ValidationError as e:
        return None, None, f"Tool 노드 설정 오류: {format_validation_errors(e)}"
    except Exception as e:
        return None, None, f"Tool 노드 검증 중 오류: {str(e)}"


class ToolNodeExecutor(NodeExecutor):
    """Executes graph-only tool nodes."""

    HANDLED_TYPES = {NodeType.TOOL}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """그래프 전용 인라인 Tool 노드를 처리 (n8n 스타일)

        처리 조건:
        - type="tool_node" (인라인 Tool 노드)
        """
        return resolve_node_type(node_data) == NodeType.TOOL

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        Tool Node 실행 - ProcessorRouter를 통해 UTCP ProcessorType으로 라우팅.

        LLM Node와 동일한 패턴:
        1. TempProcessor 생성 (processor_type="utcp")
        2. ProcessorRouter.stream_with_context() 호출
        3. 모든 이벤트 패스스루 (TOOL_EVENT_CALL, TOOL_EVENT_RESULT 등)
        4. _internal_result에서 결과 추출
        """
        # Get db and user from kwargs (passed by GraphExecutor or ParallelExecutor)
        db = kwargs.get("db")
        unit_of_work = kwargs.get("unit_of_work")
        user = kwargs.get("user") or ctx.user

        # ✅ Config 검증 (Pydantic)
        tool_name, tool_config, validation_error = _validate_tool_node_config(node_data)

        # 일관성: node_name 추출 패턴 (다른 노드들과 동일)
        fallback_name = tool_name if tool_name else f"Tool_{node_id}"
        node_name = self.resolve_node_name(node_data, fallback_name)

        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[ToolNode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        logger.info("[ToolNode] Step %s: Tool Node '%s' -> Tool '%s'", step, node_id, tool_name)

        # ✅ processor_start 이벤트 (LLM Node와 동일한 패턴)
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"UTCP Tool: {tool_name}",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type=ProcessorType.UTCP.value,
            sequence=ctx.next_sequence(),
        )

        tool_start_time = time.perf_counter()

        try:
            from kait_os_main.tools.tool_registry import get_utcp_manual

            manifest = get_utcp_manual(tool_name)
            if not manifest:
                raise ValueError(f"Tool manifest not found: {tool_name}")

            # Include db and user_id in resolver_context for native tools
            user_id = None
            if user:
                user_id = getattr(user, "user_id", None) or getattr(user, "id", None)

            resolver_context = self.build_resolver_context(
                ctx,
                step,
                {
                    PIPELINE_RUN_CACHE: ctx.cache_dict(),
                    "db": db,
                    "user_id": user_id,
                    "node_id": node_id,
                    "node_config": node_data.get("config") or node_data,
                },
            )

            # Expression 치환
            tool_args = ExpressionResolver.resolve(tool_config.copy(), resolver_context)
            if "input_data" not in tool_args and manifest.get("inputs", {}).get("properties", {}).get("input_data"):
                tool_args["input_data"] = ctx.current_input

            logger.info(
                "[ToolNode] Executing tool '%s' with resolved args: %s",
                tool_name,
                tool_args,
            )

            invocation_config = {"tool_name": tool_name, "tool_args": tool_args}
            invocation = UTCPNodeInvocation(
                node_id=node_id,
                node_name=node_name,
                description=f"Tool Node: {tool_name}",
                config=invocation_config,
                ctx=ctx,
                step=step,
                db=db,
                user=user,
                unit_of_work=unit_of_work,
                logger=logger,
            )
            async for event in invocation.stream():
                yield event
            if invocation.interrupted:
                return

            final_output = invocation.final_output
            result_metadata = invocation.result_metadata

            # [DEBUG] Check if we received any result
            if final_output is None:
                logger.warning("[ToolNode] No final output received from tool '%s' (3ms execution?)", tool_name)
            else:
                logger.info(
                    "[ToolNode] Tool '%s' execution finished. Output type: %s, Preview: %s",
                    tool_name,
                    type(final_output).__name__,
                    str(final_output)[:100],
                )

            # ✅ INPUT_INJECTION 특수 결과 감지
            if isinstance(final_output, dict) and final_output.get("__type__") == "INPUT_INJECTION":
                logger.info("[ToolNode] INPUT_INJECTION detected from tool '%s' at node '%s'", tool_name, node_id)

                tool_execution_time_ms = (time.perf_counter() - tool_start_time) * 1000
                yield evt.processor_complete(
                    step=step,
                    processor_name=tool_name,
                    execution_time_ms=tool_execution_time_ms,
                    node_id=node_id,
                )

                yield evt.input_injection(
                    text=final_output.get("text", ""),
                    attachments=final_output.get("attachments", []),
                    source_node_id=node_id,
                    step=step,
                    session_id=ctx.session_id,
                    metadata=final_output.get("metadata"),
                )

                yield {
                    "_internal": True,
                    "type": InternalEventType.INPUT_INJECTION_REQUEST.value,
                    "payload": {
                        "text": final_output.get("text", ""),
                        "attachments": final_output.get("attachments", []),
                        "metadata": final_output.get("metadata"),
                    },
                }
                return

            # ✅ 로그 기록
            tool_log = {
                "type": "tool_output",
                "tool_name": tool_name,
                "input": self.safe_truncate(ctx.current_input, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                "output": self.safe_truncate(final_output, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "config": tool_config,
                "is_user_message": False,
            }
            await ctx.add_log(tool_log)

            # ✅ executed_processors에 추가 (result_metadata 포함)
            merged_metadata = {"tool_name": tool_name, "node_type": NodeType.TOOL.value}
            if result_metadata:
                merged_metadata.update(result_metadata)

            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"tool_{node_id}",
                    "step": step,
                    "input": tool_args,
                    "output": self.safe_truncate(final_output, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                    "metadata": merged_metadata,
                    "config": invocation_config,
                }
            )

            # ✅ node_output 저장
            await ctx.set_node_output(node_id, final_output)
            logger.debug(
                "[ToolNode] Stored output for node '%s': %s",
                node_id,
                type(final_output).__name__,
            )

            tool_execution_time_ms = (time.perf_counter() - tool_start_time) * 1000

            # ✅ 완료 이벤트 (ProcessorRouter에서 processor_end는 발생하지만,
            # GraphExecutor 레벨의 processor_complete/processor_output도 발생)
            yield evt.processor_complete(
                step=step,
                processor_name=tool_name,
                execution_time_ms=tool_execution_time_ms,
                node_id=node_id,
            )

            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(final_output, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                processor_name=tool_name,
                node_id=node_id,
            )

            yield build_output_update(final_output, metadata=merged_metadata)

        except Exception as exc:
            import traceback as tb

            # HITL Interrupt는 별도 처리
            if isinstance(exc, HITLInterrupt):
                interrupt_info: InterruptInfo = exc.to_interrupt_info()
                apply_interrupt_defaults(
                    interrupt_info,
                    continue_node_id=node_id,
                    source_node_id=node_id,
                )
                yield build_interrupt_request(interrupt_info)
                return

            tb_str = tb.format_exc()
            logger.error("[ToolNode] Tool '%s' execution failed: %s", tool_name, exc)
            logger.error("[ToolNode] Full traceback:\n%s", tb_str)

            error_output = {
                ERROR: True,
                "error_type": type(exc).__name__,
                "error_code": "TOOL_EXECUTION_ERROR",
                "message": str(exc),
                "traceback": tb_str[:1000],
                "tool_name": tool_name,
                "node_id": node_id,
            }

            await ctx.set_node_output(node_id, error_output)

            yield evt.processor_error(
                step=step,
                error=str(exc),
                processor_name=tool_name,
                node_id=node_id,
                error_type=type(exc).__name__,
                traceback=tb_str,
                processor_type=ProcessorType.UTCP.value,
            )
            yield build_output_update(error_output)
            raise exc
