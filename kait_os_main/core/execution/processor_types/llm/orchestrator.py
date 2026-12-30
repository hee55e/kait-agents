# processor_types/llm/orchestrator.py
"""LLM Processor Type - Orchestrator (Refactored)."""

import asyncio
from contextlib import aclosing
import logging
from kait_os_main.core.llm_direct.base import stream_lifetime
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.response_segments import ResponseSegmentsResolver
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter
from kait_os_main.schemas.message import Message

from ..base import ProcessorType
from ..mixins.recursion import RecursionMixin
from .binding import ToolBindingManager
from .budget import TokenBudgetManager
from .context import ContextManager
from .execution import LLMExecutionFlowMixin
from .execution_pipeline import LLMExecutionPipelineService
from .initialization import InitializationManager
from .strategies.binder_strategy import BinderExecutionStrategy
from .strategies.recursion_strategy import RecursionExecutionStrategy

if TYPE_CHECKING:
    from kait_os_main.core.execution.caching.message_token_cache import MessageTokenCache

logger = logging.getLogger(__name__)
_DEFAULT_IDLE_TIMEOUT_SENTINEL = object()


class LLMProcessorType(LLMExecutionFlowMixin, ProcessorType, RecursionMixin):
    """
    LLM 실행 타입 - Orchestrator Architecture

    Responsibilities:
    - Orchestrates the execution flow
    - Delegates to specialized managers (Budget, Context, Init, Binding)
    - Manages execution strategies (Recursion vs Binder)
    """
    @classmethod
    def _get_token_cache(cls) -> "MessageTokenCache":
        """토큰 캐시 싱글톤 획득 (delegated to TokenBudgetManager)"""
        return TokenBudgetManager.get_token_cache()

    def __init__(self):
        """LLM 프로세서 타입 초기화"""
        super().__init__()
        self._handlers_initialized = False
        self._prompt_token_counter: PromptTokenCounter | None = None
        self._response_segments_resolver = ResponseSegmentsResolver()

        # Managers
        self._token_budget_manager = TokenBudgetManager()
        self._context_manager = ContextManager()
        self._initialization_manager = InitializationManager(self)
        self._binding_manager: ToolBindingManager | None = None  # Init via InitializationManager

        # Services
        self._execution_pipeline_service = LLMExecutionPipelineService()

        # Strategies
        self._strategies = {
            "recursion": RecursionExecutionStrategy(),
            "binder": BinderExecutionStrategy(),
        }

    def supports_streaming(self) -> bool:
        return True

    def get_required_config_keys(self) -> list[str]:
        return ["model"]

    def get_optional_config_keys(self) -> list[str]:
        return [
            "temperature",
            "max_tokens",
            "top_p",
            "system_prompt",
            "user_prompt",
            "input_template",
            "tools",
            "enable_tool_recursion",
            "api_key",
            "base_url",
            "max_iterations",
            "reasoning",
            "llm_stream_idle_timeout",
            "llm_stream_first_chunk_timeout",
        ]

    async def _iterate_with_timeout(self, source: AsyncGenerator[Any, None], timeout_seconds: int | None):
        """Apply timeout to async generators.

        Legacy behavior keeps per-chunk idle timeout equal to ``timeout_seconds``.
        Callers can explicitly disable post-first idle timeout by using
        ``_iterate_with_timeout_with_idle(..., idle_timeout_seconds=None)``.
        """
        async with stream_lifetime(aclosing(self._iterate_with_timeout_with_idle(
            source=source,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=_DEFAULT_IDLE_TIMEOUT_SENTINEL,
        ))) as _owned_stream:
            async for item in _owned_stream:
                yield item

    async def _iterate_with_timeout_with_idle(
        self,
        *,
        source: AsyncGenerator[Any, None],
        timeout_seconds: int | None,
        idle_timeout_seconds: int | None | object,
    ):
        effective_idle_timeout = timeout_seconds if idle_timeout_seconds is _DEFAULT_IDLE_TIMEOUT_SENTINEL else idle_timeout_seconds
        started = time.perf_counter()
        last_item_at = started
        item_count = 0
        seen_first_chunk = False
        emit_execution_trace(
            "llm.stream_timeout_wrapper.started",
            first_chunk_timeout_seconds=timeout_seconds,
            idle_timeout_seconds=effective_idle_timeout,
        )
        iterator = source.__aiter__()

        try:
            async with stream_lifetime(aclosing(source)):
                while True:
                    next_timeout = timeout_seconds if not seen_first_chunk else effective_idle_timeout
                    try:
                        if next_timeout is None:
                            item = await iterator.__anext__()
                        else:
                            item = await asyncio.wait_for(iterator.__anext__(), timeout=next_timeout)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError as exc:
                        if timeout_seconds is None and effective_idle_timeout is None:
                            raise
                        timeout_phase = "first_chunk" if not seen_first_chunk else "idle"
                        emit_execution_trace(
                            "llm.stream_timeout_wrapper.timeout",
                            status="error",
                            timeout_phase=timeout_phase,
                            timeout_seconds=next_timeout,
                            item_count=item_count,
                            seen_first_chunk=seen_first_chunk,
                            last_item_age_ms=int((time.perf_counter() - last_item_at) * 1000),
                            duration_ms=int((time.perf_counter() - started) * 1000),
                        )
                        if not seen_first_chunk:
                            raise TimeoutError(f"LLM stream first chunk timeout after {timeout_seconds} seconds") from exc
                        raise TimeoutError(f"LLM stream idle timeout after {next_timeout} seconds") from exc
                    item_count += 1
                    if not seen_first_chunk:
                        seen_first_chunk = True
                        emit_execution_trace(
                            "llm.stream_timeout_wrapper.first_item",
                            item_count=item_count,
                            first_item_ms=int((time.perf_counter() - started) * 1000),
                            item_python_type=type(item).__name__,
                        )
                    last_item_at = time.perf_counter()
                    yield item
        finally:
            emit_execution_trace(
                "llm.stream_timeout_wrapper.finished",
                item_count=item_count,
                seen_first_chunk=seen_first_chunk,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

    # --- Delegated Methods (Budget) ---

    def _ensure_prompt_token_counter(self, model_name: str) -> PromptTokenCounter:
        return self._token_budget_manager.ensure_prompt_token_counter(model_name)

    def _resolve_output_reserve(self, processor_config: dict[str, Any]) -> int | None:
        return self._token_budget_manager.resolve_output_reserve(processor_config)

    def _enforce_input_token_budget(
        self,
        messages: list[Message],
        model_name: str,
        processor_name: str,
        processor_config: dict[str, Any],
        *,
        messages_already_projected: bool = False,
    ) -> bool:
        return self._token_budget_manager.enforce_input_token_budget(
            messages,
            model_name,
            processor_name,
            processor_config,
            messages_already_projected=messages_already_projected,
        )

    # --- Initialization ---

    def _initialize_handlers(self, context: dict[str, Any]):
        """Delegated to InitializationManager"""
        self._initialization_manager.initialize_handlers(context)

    # --- Execution Strategy Selection ---

    def _select_execution_strategy(
        self,
        processor: Any,
        config: dict[str, Any],
        context: dict[str, Any],
        bound_tool_names: list[str] | None = None,
    ) -> str:
        # 1. Manual override
        manual_mode = config.get("execution_strategy")
        if manual_mode in self._strategies:
            return manual_mode

        # 2. Heuristic based on tools (Binder support)
        if bound_tool_names:
            has_navigation = any(name.startswith("goto_") for name in bound_tool_names)
            has_traditional_tools = any(not name.startswith("goto_") for name in bound_tool_names)

            if has_navigation and not has_traditional_tools:
                logger.info("[LLMProcessorType] 🚀 Found only navigation tools, selecting 'binder' strategy")
                return "binder"

        return "recursion"

    async def _get_ai_response(
        self, llm, messages, processor, iteration, step, total_steps, execution_logs, session_id_str, **kwargs
    ) -> AsyncGenerator[Any, None]:
        """AI 응답 획득 파이프라인 호출(서비스 위임)."""
        async with stream_lifetime(aclosing(self._execution_pipeline_service.get_ai_response(
            processor_type=self,
            llm=llm,
            messages=messages,
            processor=processor,
            iteration=iteration,
            step=step,
            total_steps=total_steps,
            execution_logs=execution_logs,
            session_id_str=session_id_str,
            **kwargs,
        ))) as _owned_stream:
            async for event in _owned_stream:
                yield event

    def describe(self) -> dict[str, Any]:
        """타입 설명"""
        return {
            **super().describe(),
            "description": "AI 모델 실행 타입 - Orchestrator Architecture",
            "features": [
                "모든 LLM 프로바이더 지원",
                "RecursionMixin을 통한 도구 재귀",
                "스트리밍 응답",
                "멀티모달 지원",
                "Context Filter 통합",
                "Binder Strategies",
            ],
        }
