"""Graph-only LLM node executor."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import NodeType, ProcessorType
from kait_os_main.core.common.interrupts import InterruptInfo, apply_interrupt_defaults
from kait_os_main.core.config import Config
from kait_os_main.core.orchestration.graph.execution.context_keys import PIPELINE_RUN_CACHE

from ...events import event as evt
from ...internal_events import build_interrupt_request, build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ..validation import build_config_error_events
from .llm_node_config import resolve_llm_config_expressions, validate_llm_node_config
from .llm_node_prompt import prepare_prompt_input, sanitize_multimodal_snapshot, substitute_expressions
from .llm_node_runtime import (
    LLMStreamState,
    build_merged_metadata,
    build_pipeline_state,
    build_temp_processor,
    create_processor_router,
    process_stream_event,
)

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def _validate_llm_node_config(node_data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Backward-compatible wrapper."""
    return validate_llm_node_config(node_data)


class LLMNodeExecutor(NodeExecutor):
    """Executes graph-only LLM nodes (no DB persistence)."""

    HANDLED_TYPES = {NodeType.LLM}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        return resolve_node_type(node_data) == NodeType.LLM

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        node_name = self.resolve_node_name(node_data, f"LLM_{node_id}")
        user = kwargs.get("user")

        llm_config, validation_error = self._prepare_llm_config(
            node_id=node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
            kwargs=kwargs,
        )
        if llm_config is None:
            async for error_event in self._emit_validation_errors(
                node_id=node_id,
                node_name=node_name,
                step=step,
                ctx=ctx,
                validation_error=validation_error,
            ):
                yield error_event
            return

        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"Graph LLM: {llm_config.get('model', 'default')}",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type=ProcessorType.LLM.value,
            sequence=ctx.next_sequence(),
        )

        llm_start_time = time.perf_counter()
        stream_state = LLMStreamState()

        try:
            self._ensure_llm_processor_type_registered()
            temp_processor = build_temp_processor(node_name=node_name, llm_config=llm_config, user=user, ctx_user_id=ctx.user_id)
            prompt_result, llm_config = self._prepare_prompt_context(
                node_id=node_id,
                node_data=node_data,
                ctx=ctx,
                llm_config=llm_config,
                temp_processor=temp_processor,
            )
            pipeline_state = build_pipeline_state(ctx=ctx, node_id=node_id, step=step, user=user)
            async for emitted_event in self._stream_processor_events(
                node_id=node_id,
                step=step,
                ctx=ctx,
                kwargs=kwargs,
                user=user,
                temp_processor=temp_processor,
                prompt_result=prompt_result,
                pipeline_state=pipeline_state,
                stream_state=stream_state,
            ):
                yield emitted_event
            if stream_state.interrupted:
                return

            output_snapshot, merged_metadata = await self._persist_execution_result(
                node_id=node_id,
                node_name=node_name,
                node_data=node_data,
                ctx=ctx,
                step=step,
                llm_config=llm_config,
                stream_state=stream_state,
                prompt_result=prompt_result,
            )
            execution_time_ms = (time.perf_counter() - llm_start_time) * 1000
            async for completion_event in self._emit_completion_events(
                node_id=node_id,
                node_name=node_name,
                step=step,
                execution_time_ms=execution_time_ms,
                stream_state=stream_state,
                final_output=stream_state.final_output,
                output_snapshot=output_snapshot,
                merged_metadata=merged_metadata,
            ):
                yield completion_event
        except Exception as exc:  # pragma: no cover - defensive
            async for error_event in self._emit_execution_exception(node_id=node_id, node_name=node_name, step=step, exc=exc):
                yield error_event
            raise

    def _prepare_llm_config(
        self,
        *,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        kwargs: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None]:
        llm_config, validation_error = validate_llm_node_config(node_data)
        if validation_error:
            logger.warning("[LLMNode] Config validation failed for %s: %s", node_id, validation_error)
            return None, validation_error

        resolver_context = self.build_resolver_context(
            ctx,
            step,
            {
                "env": self._get_env_variables(ctx),
                PIPELINE_RUN_CACHE: ctx.cache_dict(),
                "db": kwargs.get("db"),
                "node_id": node_id,
            },
        )
        resolved_config = resolve_llm_config_expressions(llm_config, resolver_context)
        logger.info(
            "[LLMNode] Resolved config for '%s': model=%s max_tokens=%s temperature=%s",
            node_data.get("name") or node_data.get("label") or node_id,
            resolved_config.get("model"),
            resolved_config.get("max_tokens"),
            resolved_config.get("temperature"),
        )
        return resolved_config, None

    async def _emit_validation_errors(
        self,
        *,
        node_id: str,
        node_name: str,
        step: int,
        ctx: "ExecutionContext",
        validation_error: str | None,
    ) -> AsyncGenerator[Any, None]:
        for event in build_config_error_events(
            logger=logger,
            logger_tag="[LLMNode]",
            node_id=node_id,
            node_name=node_name,
            step=step,
            error_message=validation_error or "알 수 없는 LLM 노드 설정 오류",
            ctx=ctx,
        ):
            yield event

    def _ensure_llm_processor_type_registered(self) -> None:
        from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry

        registry = ProcessorTypeRegistry()
        llm_processor_type = registry.get(ProcessorType.LLM.value)
        if not llm_processor_type:
            logger.warning("[GraphExecutor] LLM Processor Type not registered, continuing")

    def _prepare_prompt_context(
        self,
        *,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        llm_config: dict[str, Any],
        temp_processor: Any,
    ):
        node_outputs = ctx.get_node_outputs()
        await_outputs = ctx.get_await_outputs(node_id)
        await_merged = None
        if ctx.has_await_dependencies(node_id) and ctx.are_await_dependencies_satisfied(node_id):
            await_merged = ctx.get_await_merged_input(node_id)

        prompt_result = prepare_prompt_input(
            llm_config=llm_config,
            node_data=node_data,
            current_input=ctx.current_input,
            node_outputs=node_outputs,
            await_outputs=await_outputs,
            await_merged=await_merged,
            attachments=ctx.attachments,
        )

        logger.debug(
            "[LLMNode] Input processing - node_id=%s template=%s await_keys=%s raw_input_len=%d",
            node_id,
            prompt_result.user_prompt_template[:50] if prompt_result.user_prompt_template else "NONE",
            list(await_outputs.keys()) if await_outputs else [],
            len(str(prompt_result.raw_input)) if prompt_result.raw_input else 0,
        )

        system_prompt = llm_config.get("system_prompt", "")
        if system_prompt:
            resolved_system_prompt = substitute_expressions(
                system_prompt,
                prompt_result.input_text,
                prompt_result.raw_input,
                node_outputs,
                await_outputs,
                await_merged,
            )
            llm_config = {**llm_config, "system_prompt": resolved_system_prompt}
            temp_processor.config = llm_config
        return prompt_result, llm_config

    async def _stream_processor_events(
        self,
        *,
        node_id: str,
        step: int,
        ctx: "ExecutionContext",
        kwargs: dict[str, Any],
        user: Any,
        temp_processor: Any,
        prompt_result: Any,
        pipeline_state: dict[str, Any],
        stream_state: LLMStreamState,
    ) -> AsyncGenerator[Any, None]:
        processor_router = create_processor_router(ctx=ctx, user=user, db=kwargs.get("db"))
        multimodal_content = prompt_result.extracted_multimodal or None
        context = {"context": None}

        async for event in processor_router.stream_with_context(
            processor=temp_processor,
            input_text=prompt_result.input_text,
            context=context,
            execution_logs=ctx.accumulated_logs,
            step=step,
            total_steps=ctx.total_steps,
            multimodal_content=multimodal_content,
            pipeline_state=pipeline_state,
            node_config=None,
            unit_of_work=kwargs.get("unit_of_work"),
            executor_config=kwargs.get("executor_config"),
        ):
            processed_event, interrupt_info = process_stream_event(
                event=event,
                state=stream_state,
                node_id=node_id,
                parallel_group_id=ctx.parallel_group_id,
            )
            if interrupt_info:
                interrupt_payload: InterruptInfo = interrupt_info
                apply_interrupt_defaults(
                    interrupt_payload,
                    continue_node_id=node_id,
                    source_node_id=node_id,
                )
                stream_state.interrupted = True
                yield build_interrupt_request(interrupt_payload)
                return
            if processed_event is not None:
                yield processed_event

    async def _persist_execution_result(
        self,
        *,
        node_id: str,
        node_name: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        llm_config: dict[str, Any],
        stream_state: LLMStreamState,
        prompt_result: Any,
    ) -> tuple[Any, dict[str, Any]]:
        logger.info("[GraphExecutor] LLM node '%s' completed. Output length: %s", node_name, len(str(stream_state.final_output)))
        await ctx.set_node_output(node_id, stream_state.full_output)

        llm_log = {
            "type": "llm_output",
            "node_name": node_name,
            "input": self.safe_truncate(prompt_result.input_text, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
            "raw_input": self.safe_truncate(prompt_result.raw_input, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
            "output": self.safe_truncate(stream_state.final_output, Config.PIPELINE_MAX_INPUT_STORAGE),
            "step": step,
            "total_steps": ctx.total_steps,
            "config": llm_config,
            "is_user_message": False,
        }
        await ctx.add_log(llm_log)

        merged_metadata = build_merged_metadata(
            llm_config=llm_config,
            node_id=node_id,
            input_type=ctx.input_type,
            result_metadata=stream_state.result_metadata,
        )
        input_snapshot = {
            "text": prompt_result.input_text,
            "raw_input": sanitize_multimodal_snapshot(prompt_result.raw_multimodal_input),
            "multimodal": sanitize_multimodal_snapshot(prompt_result.extracted_multimodal) or None,
        }
        output_snapshot = stream_state.full_output if stream_state.full_output not in (None, "", []) else stream_state.final_output
        output_for_storage = (
            self.safe_truncate(output_snapshot, Config.PIPELINE_MAX_OUTPUT_STORAGE)
            if isinstance(output_snapshot, str)
            else output_snapshot
        )
        await ctx.add_executed_processor(
            {
                "processor_name": node_name,
                "processor_id": f"llm_{node_id}",
                "step": step,
                "input": input_snapshot,
                "output": output_for_storage,
                "metadata": merged_metadata,
                "config": self.build_config_for_finalizer(node_data),
            }
        )
        return output_snapshot, merged_metadata

    async def _emit_completion_events(
        self,
        *,
        node_id: str,
        node_name: str,
        step: int,
        execution_time_ms: float,
        stream_state: LLMStreamState,
        final_output: Any,
        output_snapshot: Any,
        merged_metadata: dict[str, Any],
    ) -> AsyncGenerator[Any, None]:
        if not stream_state.has_streamed:
            # processor_output.output is merged into the assistant content block by the chat UI,
            # so this LLM prose is answer text, not a trace preview. Bounding it with
            # PIPELINE_OUTPUT_PREVIEW_LENGTH truncates the user-visible answer.
            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(final_output, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                processor_name=node_name,
                node_id=node_id,
            )
        yield evt.processor_complete(
            step=step,
            processor_name=node_name,
            execution_time_ms=execution_time_ms,
            node_id=node_id,
        )
        yield build_output_update(output_snapshot, metadata=merged_metadata)

    async def _emit_execution_exception(
        self,
        *,
        node_id: str,
        node_name: str,
        step: int,
        exc: Exception,
    ) -> AsyncGenerator[Any, None]:
        import traceback as tb

        traceback_text = tb.format_exc()
        logger.error("[GraphExecutor] LLM node '%s' execution failed: %s", node_name, exc)
        logger.error("[GraphExecutor] Full traceback:\n%s", traceback_text)
        yield evt.processor_error(
            step=step,
            error=str(exc),
            processor_name=node_name,
            node_id=node_id,
            error_type=type(exc).__name__,
            traceback=traceback_text,
            processor_type=ProcessorType.LLM.value,
        )
        yield build_output_update(f"LLM 실행 오류: {exc}")
