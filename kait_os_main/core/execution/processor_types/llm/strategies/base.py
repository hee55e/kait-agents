"""
Execution Strategy Base for LLM Processor
"""
from abc import ABC, abstractmethod
from typing import Any, AsyncGenerator, Callable
from kait_os_main.schemas.message import Message

class LlmExecutionStrategy(ABC):
    """
    Base class for LLM execution strategies.
    Defines how the LLM should interact with tools and segments.
    """
    
    @abstractmethod
    async def execute(
        self,
        processor_instance: Any, # The LLMProcessorType instance
        messages: list[Message],
        llm: Any,
        processor: Any,
        processor_config: dict[str, Any],
        execution_logs: list[dict[str, Any]],
        session_id_str: str,
        step: int,
        total_steps: int,
        streaming_enabled: bool,
        get_ai_response: Callable,
        segment_recorder: Any = None,
        **kwargs: Any
    ) -> AsyncGenerator[Any, None]:
        """Execute the strategy and yield events."""
        pass
