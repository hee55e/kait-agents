"""Recursion loop façade.

외부 계약(RecursionMixin public methods)은 유지하고,
실제 구현은 책임별 모듈로 분리합니다.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import Any

from .exceptions import HITLResumeInfo
from .loop_hitl_impl import execute_hitl_process, handle_hitl_resume_flow
from .loop_runner import RecursionLoopRunner
from .state import RecursionState


class RecursionMixin:
    """도구 호출-응답 재귀 루프를 제공하는 믹스인."""

    async def run_recursion_loop(
        self,
        messages: list[Any],
        llm,
        processor,
        processor_config: dict[str, Any],
        execution_logs: list[dict[str, Any]],
        session_id_str: str,
        step: int,
        total_steps: int,
        streaming_enabled: bool,
        get_ai_response: Callable,
        user_id_str: str | None = None,
        ai_instance_id_str: str | None = None,
        execution_id_str: str | None = None,
        pipeline_state: dict[str, Any] | None = None,
        turn_id_str: str | None = None,
        input_text: str = "",
        multimodal_content: Any = None,
        max_iterations: int = 0,
        control_mode: str = "auto",
        decision_timeout: float | None = None,
        segment_recorder=None,
        hitl_resume_info: HITLResumeInfo | None = None,
        checkpoint_writer=None,
        structured_hitl_resume: Any | None = None,
        unit_of_work: Any | None = None,
    ) -> AsyncGenerator[Any, None]:
        """도구 호출-응답 재귀 루프 실행."""
        _ = decision_timeout

        runner = RecursionLoopRunner(
            mixin=self,
            messages=messages,
            llm=llm,
            processor=processor,
            processor_config=processor_config,
            execution_logs=execution_logs,
            session_id_str=session_id_str,
            step=step,
            total_steps=total_steps,
            streaming_enabled=streaming_enabled,
            get_ai_response=get_ai_response,
            user_id_str=user_id_str,
            ai_instance_id_str=ai_instance_id_str,
            execution_id_str=execution_id_str,
            pipeline_state=pipeline_state,
            turn_id_str=turn_id_str,
            input_text=input_text,
            multimodal_content=multimodal_content,
            max_iterations=max_iterations,
            control_mode=control_mode,
            segment_recorder=segment_recorder,
            hitl_resume_info=hitl_resume_info,
            checkpoint_writer=checkpoint_writer,

            structured_hitl_resume=structured_hitl_resume,

            unit_of_work=unit_of_work,
        )
        async for event in runner.run():
            yield event

    async def _handle_hitl_resume_flow(
        self,
        hitl_resume_info: HITLResumeInfo,
        recursion_state: RecursionState,
        streaming_enabled: bool,
        resume_context: dict[str, Any],
    ) -> AsyncGenerator[str, None]:
        """HITL 재개 흐름 처리 로직."""
        async for event in handle_hitl_resume_flow(
            hitl_resume_info=hitl_resume_info,
            recursion_state=recursion_state,
            streaming_enabled=streaming_enabled,
            resume_context=resume_context,
        ):
            yield event

    async def _execute_hitl_process(
        self,
        hitl_event: dict,
        tool_calls: list[dict],
        recursion_state: RecursionState,
        session_id_str: str | None,
        user_id_str: str | None,
        ai_instance_id_str: str | None,
        execution_id_str: str | None,
        turn_id_str: str | None,
        unit_of_work: Any | None,
        messages: list[Any] | None,
        processor: Any,
        processor_config: dict,
        step: int,
        iteration: int,
        streaming_enabled: bool,
        checkpoint_writer=None,
    ) -> AsyncGenerator[Any, None]:
        """HITL interruption 처리 및 decision 대기 로직."""
        async for event in execute_hitl_process(
            tool_handler=self.tool_handler,
            hitl_event=hitl_event,
            tool_calls=tool_calls,
            recursion_state=recursion_state,
            session_id_str=session_id_str,
            user_id_str=user_id_str,
            ai_instance_id_str=ai_instance_id_str,
            execution_id_str=execution_id_str,
            turn_id_str=turn_id_str,
            unit_of_work=unit_of_work,
            messages=messages,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            streaming_enabled=streaming_enabled,
            checkpoint_writer=checkpoint_writer,
        ):
            yield event


__all__ = ["RecursionMixin"]
