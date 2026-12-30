"""
Script Node Executor - 가벼운 데이터 변환용 Glue Logic 노드

LLM 노드와 Tool 노드 사이의 데이터 포맷 변환, 필터링, 가공 등
간단한 Python 로직을 실행합니다.

기존 SandboxNodeExecutor와 다른 점:
- 더 가벼운 용도 (데이터 변환)
- DB 조회 없이 인라인 코드만 실행
- node_type = "script_node"
"""

from __future__ import annotations

import logging
import time
import traceback
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.segment import create_segment
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from kait_os_main.core.config import Config
from kait_os_main.core.sandbox.presets import PRESET_SCRIPT_NODE, get_sandbox_preset

from ...events import event as evt
from ...internal_events import build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ...execution.context_keys import ERROR
from ..validation import build_config_error_events
from .script_node_config import (
    ScriptExecutionSettings,
    build_script_execution_settings,
    validate_script_node_config,
)
from .script_node_context import build_script_execution_context
from .script_node_runtime import (
    execute_script_sandboxed,
)

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)
_SCRIPT_NODE_PRESET = get_sandbox_preset(PRESET_SCRIPT_NODE)
_SCRIPT_NODE_RUNTIME_TYPE = "script_node"


def _validate_script_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Backward-compatible wrapper."""
    return validate_script_node_config(config)


class ScriptNodeExecutor(NodeExecutor):
    """
    Script Node Executor - 경량 Python 코드 실행

    Glue Logic 용도:
    - 노드 A의 JSON 출력을 노드 B의 입력 형식으로 변환
    - 조건부 필터링
    - 데이터 가공/포맷팅

    보안/안정성:
    - SandboxInterface 단일 계약 실행 (구현체 직접 의존 제거)
    - 허용된 모듈만 import 가능
    - profile별 sandbox provider에서 실행 정책을 일관되게 강제

    설계 원칙:
    - ScriptNode는 "경량 변환" 책임만 가진다.
    - 강격리/멀티테넌트 보안 실행은 SandboxNode가 담당한다.
    """

    HANDLED_TYPES = {NodeType.SCRIPT}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """script_node 타입 처리"""
        return resolve_node_type(node_data) == NodeType.SCRIPT

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """Script 노드 실행."""
        node_name = self.resolve_node_name(node_data, f"Script_{node_id}")
        raw_config = node_data.get("config", {})

        validated_config, validation_error = _validate_script_node_config(raw_config)
        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[ScriptNode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        settings = build_script_execution_settings(
            validated_config,
            default_timeout=float(_SCRIPT_NODE_PRESET.timeout_seconds),
            default_use_isolation=bool(_SCRIPT_NODE_PRESET.use_isolation),
        )

        logger.info("[ScriptNode] Step %s: Script Node '%s'", step, node_id)
        yield evt.processor_start(
            step=step,
            name=node_name,
            description="Script: Data Transformation",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type=_SCRIPT_NODE_RUNTIME_TYPE,
            sequence=ctx.next_sequence(),
        )

        start_time = time.perf_counter()

        try:
            result = await self._run_script(
                node_id=node_id,
                ctx=ctx,
                step=step,
                settings=settings,
            )
            execution_time_ms = (time.perf_counter() - start_time) * 1000

            async for event in self._emit_success_events(
                node_id=node_id,
                node_name=node_name,
                node_data=node_data,
                ctx=ctx,
                step=step,
                result=result,
                execution_time_ms=execution_time_ms,
                segment_persist=settings.segment_persist,
            ):
                yield event

        except SyntaxError as exc:
            async for event in self._emit_syntax_error(
                node_id=node_id,
                node_name=node_name,
                ctx=ctx,
                step=step,
                error=exc,
            ):
                yield event

        except Exception as exc:
            async for event in self._emit_execution_error(
                node_id=node_id,
                node_name=node_name,
                ctx=ctx,
                step=step,
                error=exc,
            ):
                yield event
            raise

    async def _run_script(
        self,
        *,
        node_id: str,
        ctx: "ExecutionContext",
        step: int,
        settings: ScriptExecutionSettings,
    ) -> Any:
        resolver_context = self.build_resolver_context(ctx, step)
        resolved_variables = ExpressionResolver.resolve(settings.input_variables.copy(), resolver_context)
        exec_context = self._build_execution_context(ctx, resolved_variables, node_id)
        # Positional call keeps compatibility with deprecated monkeypatch signatures in workbench tests.
        return await self._execute_sandboxed(
            settings.code,
            ctx.current_input,
            exec_context,
            settings.timeout_seconds,
            settings.use_isolation,
        )

    async def _emit_success_events(
        self,
        *,
        node_id: str,
        node_name: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        result: Any,
        execution_time_ms: float,
        segment_persist: bool,
    ) -> AsyncGenerator[Any, None]:
        await ctx.set_node_output(node_id, result)

        script_log = {
            "type": "script_output",
            "node_name": node_name,
            "input": self.safe_truncate(ctx.current_input, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
            "output": self.safe_truncate(result, Config.PIPELINE_MAX_INPUT_STORAGE),
            "step": step,
            "total_steps": ctx.total_steps,
            "is_user_message": False,
        }
        await ctx.add_log(script_log)

        segment = create_segment(
            segment_type="script_result",
            content=self.safe_truncate(result, Config.PIPELINE_MAX_OUTPUT_STORAGE),
            persist=segment_persist,
            stream=True,
            step=step,
            node_id=node_id,
            processor_name=node_name,
            group_id=ctx.parallel_group_id,
        )
        await ctx.add_output_segment(segment)

        await ctx.add_executed_processor(
            {
                "processor_name": node_name,
                "processor_id": f"script_{node_id}",
                "step": step,
                "output": self.safe_truncate(result, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                "metadata": {
                    "node_type": NodeType.SCRIPT.value,
                    "execution_time_ms": execution_time_ms,
                },
                "config": self.build_config_for_finalizer(node_data),
            }
        )

        yield evt.processor_output(
            step=step,
            output=result,
            processor_name=node_name,
            node_id=node_id,
        )
        yield evt.processor_complete(
            step=step,
            processor_name=node_name,
            execution_time_ms=execution_time_ms,
            node_id=node_id,
        )
        yield build_output_update(result, metadata={"node_name": node_name})

    async def _emit_syntax_error(
        self,
        *,
        node_id: str,
        node_name: str,
        ctx: "ExecutionContext",
        step: int,
        error: SyntaxError,
    ) -> AsyncGenerator[Any, None]:
        error_msg = f"Syntax error at line {error.lineno}: {error.msg}"
        logger.error("[ScriptNode] %s: %s", node_id, error_msg)

        error_output = {
            ERROR: True,
            "error_type": "SyntaxError",
            "error_code": "SCRIPT_SYNTAX_ERROR",
            "message": error_msg,
            "line": error.lineno,
            "offset": error.offset,
            "node_id": node_id,
            "node_name": node_name,
        }
        await ctx.set_node_output(node_id, error_output)

        yield evt.processor_error(
            step=step,
            error=error_msg,
            processor_name=node_name,
        )
        yield evt.script_syntax_error(
            node_id=node_id,
            line=error.lineno,
            offset=error.offset,
            message=error.msg,
            text=error.text,
        )
        yield build_output_update(error_output)

    async def _emit_execution_error(
        self,
        *,
        node_id: str,
        node_name: str,
        ctx: "ExecutionContext",
        step: int,
        error: Exception,
    ) -> AsyncGenerator[Any, None]:
        tb = traceback.format_exc()
        error_msg = f"Script execution error: {str(error)}"
        logger.error("[ScriptNode] %s: %s\n%s", node_id, error_msg, tb)

        error_output = {
            ERROR: True,
            "error_type": type(error).__name__,
            "error_code": "SCRIPT_EXECUTION_ERROR",
            "message": str(error),
            "traceback": tb[:1000],
            "node_id": node_id,
            "node_name": node_name,
        }
        await ctx.set_node_output(node_id, error_output)

        yield evt.processor_error(
            step=step,
            error=error_msg,
            processor_name=node_name,
        )
        yield evt.script_execution_error(
            node_id=node_id,
            error_type=type(error).__name__,
            message=str(error),
            traceback=tb,
        )
        yield build_output_update(error_output)

    def _build_execution_context(
        self,
        ctx: "ExecutionContext",
        variables: dict[str, Any],
        node_id: str | None = None,
    ) -> dict[str, Any]:
        """스크립트 실행 컨텍스트 구성."""
        return build_script_execution_context(ctx, variables, node_id=node_id)

    async def _execute_sandboxed(
        self,
        code: str,
        input_data: Any,
        exec_context: dict[str, Any],
        timeout_seconds: float,
        use_isolation: bool,
    ) -> Any:
        return await execute_script_sandboxed(
            code=code,
            input_data=input_data,
            exec_context=exec_context,
            timeout_seconds=timeout_seconds,
            logger=logger,
            use_isolation=use_isolation,
            preset_name=PRESET_SCRIPT_NODE,
        )
