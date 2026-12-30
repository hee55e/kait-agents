"""
Binder Execution Strategy Implementation
Handles non-recursive, direct execution of tools after the AI response is completed.
"""
import logging
import json
from typing import Any, AsyncGenerator, Callable
from .base import LlmExecutionStrategy
from kait_os_main.schemas.message import Message
from kait_os_main.core.common.enums import SegmentType

logger = logging.getLogger(__name__)

class BinderExecutionStrategy(LlmExecutionStrategy):
    """
    Binder strategy: AI finishes its response entirely, 
    and tools are executed as side-effects without recursion.
    """
    
    async def execute(
        self,
        processor_instance: Any,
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
        """
        Executes a single-pass response and then triggers binder tools.
        """
        logger.info("[BinderStrategy] 🚀 Starting single-pass binder execution")
        
        ai_message = None
        ai_text = ""
        tool_calls = []
        
        # 1. Get AI response (Single Turn)
        # Note: iteration=0 is hardcoded for Binder mode
        async for event in get_ai_response(
            llm=llm,
            messages=messages,
            processor=processor,
            iteration=0,
            step=step,
            total_steps=total_steps,
            execution_logs=execution_logs,
            session_id_str=session_id_str,
        ):
            if isinstance(event, tuple) and len(event) == 3:
                ai_message, ai_text, tool_calls = event
            else:
                # Regular SSE events (tokens, segments, etc.)
                yield event

        # 2. Process tool calls as Binders (No recursion)
        if tool_calls:
            logger.info(f"[BinderStrategy] ⚙️ Executing {len(tool_calls)} binder tools as side-effects")
            
            # Execute tools via tool_handler
            # Note: iteration=0, recursion_id reflects binder mode
            tool_events = await processor_instance.tool_handler.execute_tool_calls(
                tool_calls=tool_calls,
                processor=processor,
                processor_config=processor_config,
                step=step,
                iteration=0,
                streaming_enabled=streaming_enabled,
                recursion_id=f"binder_{session_id_str}"
            )
            
            # Yield tool events to the client
            for te in tool_events:
                # te is usually a JSON string for SSE
                yield te
                
                # Record events in the segment recorder if available
                if segment_recorder:
                    try:
                        event_data = json.loads(te) if isinstance(te, str) else te
                        event_type = event_data.get("event")
                        payload = event_data.get("data", {})
                        
                        if event_type in ["tool_call", "tool_result", "tool_error"]:
                            segment_recorder.record_tool_event_from_execution(
                                event=event_type,
                                payload=payload,
                                processor_name=processor.name,
                                step=step,
                                iteration=0
                            )
                        elif event_type == SegmentType.VISUAL_BLOCK.value:
                            segment_recorder.record_visual_block(
                                visual_block=payload.get("visual_block", {}),
                                processor_name=processor.name,
                                step=step,
                                iteration=0
                            )
                    except Exception as e:
                        logger.error(f"[BinderStrategy] Error recording segment: {e}")

        # 3. Finalize
        # Return the final results in the expected tuple format
        yield (ai_text, [], {"status": "completed", "mode": "binder"}, [ai_message] if ai_message else [])
