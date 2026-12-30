"""
Recursion Strategy Implementation
Delegates to RecursionMixin for the actual loop execution.
"""
from collections.abc import Mapping
from typing import Any, AsyncGenerator, Callable

from kait_os_main.core.execution.browser_auth_wait import BROWSER_AUTH_RESUME_KEY
from kait_os_main.core.execution.park_wait import get_park_kind, registered_park_kinds
from kait_os_main.core.runtime.ports.execution import load_browser_auth_resume, load_park_resume
from kait_os_main.core.runtime.service_ports import (
    get_bound_execution_process_identity,
    get_recursion_hitl_structured_resume_schema,
    verify_structured_recursion_hitl_resume_consumer,
)
from kait_os_main.schemas.message import Message

from .base import LlmExecutionStrategy


def _park_resume_locator(metadata: Mapping) -> Any:
    """Find a park resume locator without naming a kind.

    Each kind keys its locator by its own vocabulary so an already-parked row
    stays readable across releases, but the reader must not hardcode a second
    kind name: it asks every registered kind's key instead.
    """
    for kind_name in registered_park_kinds():
        value = metadata.get(get_park_kind(kind_name).vocabulary.resume_key)
        if value is not None:
            return value
    return None


class RecursionExecutionStrategy(LlmExecutionStrategy):
    """
    Standard recursion strategy.
    AI calling tools and receiving results in a loop.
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
        Delegates to the processor_instance's run_recursion_loop.
        This allows a gradual migration from RecursionMixin to Strategy pattern.
        """
        pipeline_state = kwargs.get("pipeline_state")
        pipeline_state = pipeline_state if isinstance(pipeline_state, dict) else {}
        request_metadata = pipeline_state.get("request_metadata")
        request_metadata = request_metadata if isinstance(request_metadata, Mapping) else {}
        structured_resume = request_metadata.get("structured_recursion_hitl_resume")
        verified_structured_resume = None
        execution_id_str = kwargs.get("execution_id_str")
        input_text = kwargs.get("input_text", "")

        browser_locator = request_metadata.get(BROWSER_AUTH_RESUME_KEY)
        # A browser locator owns the legacy path below; only look for another
        # kind's locator when this is not a browser continuation.
        park_locator = None if browser_locator is not None else _park_resume_locator(request_metadata)
        if browser_locator is not None:
            if structured_resume is not None or not isinstance(browser_locator, Mapping):
                raise RuntimeError("invalid or conflicting browser auth resume locator")
            unit_of_work = kwargs.get("unit_of_work")
            if not callable(getattr(unit_of_work, "open", None)):
                raise RuntimeError("browser auth continuation requires unit_of_work")
            verified_structured_resume, transcript = await load_browser_auth_resume(
                locator=browser_locator, execution_id=execution_id_str, turn_id=kwargs.get("turn_id"),
                unit_of_work=unit_of_work,
            )
            messages = [Message.from_dict(dict(item)) for item in transcript]
            input_text = ""
            restore_admission = getattr(get_ai_response, "_restore_verified_continuation_admission", None)
            if callable(restore_admission):
                restore_admission()
        elif park_locator is not None:
            if structured_resume is not None or not isinstance(park_locator, Mapping):
                raise RuntimeError("invalid or conflicting park resume locator")
            unit_of_work = kwargs.get("unit_of_work")
            if not callable(getattr(unit_of_work, "open", None)):
                raise RuntimeError("park continuation requires unit_of_work")
            verified_structured_resume, transcript = await load_park_resume(
                locator=park_locator, execution_id=execution_id_str, turn_id=kwargs.get("turn_id"),
                unit_of_work=unit_of_work,
            )
            messages = [Message.from_dict(dict(item)) for item in transcript]
            input_text = ""
            restore_admission = getattr(get_ai_response, "_restore_verified_continuation_admission", None)
            if callable(restore_admission):
                restore_admission()
        elif structured_resume is not None:
            if not isinstance(structured_resume, Mapping):
                raise RuntimeError("structured recursion HITL resume marker must be an object")
            if structured_resume.get("schema") != get_recursion_hitl_structured_resume_schema():
                raise RuntimeError("unsupported structured recursion HITL resume schema")
            unit_of_work = kwargs.get("unit_of_work")
            if not callable(getattr(unit_of_work, "open", None)):
                raise RuntimeError("structured recursion HITL resume requires unit_of_work")
            process_identity = get_bound_execution_process_identity()
            if process_identity is None:
                raise RuntimeError(
                    "structured recursion HITL resume requires server-owned runner identity"
                )
            verified_structured_resume = (
                await verify_structured_recursion_hitl_resume_consumer(
                    structured_resume=structured_resume,
                    continuation_execution_id=execution_id_str,
                    unit_of_work=unit_of_work,
                    process_identity=process_identity,
                )
            )
            transcript = verified_structured_resume.structured_resume.get(
                "pre_wait_transcript"
            )
            if not isinstance(transcript, list):
                raise RuntimeError(
                    "structured recursion HITL resume pre_wait_transcript must be an array"
                )
            try:
                messages = [Message.from_dict(dict(item)) for item in transcript]
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "structured recursion HITL resume transcript is invalid"
                ) from exc
            # The successor is a source-bound continuation, not a new owner turn.
            # Drop any assembled blank/original input and restore only the durable
            # pre-wait transcript before consuming the decided occurrence.
            input_text = ""
            restore_admission = getattr(
                get_ai_response, "_restore_verified_continuation_admission", None
            )
            if callable(restore_admission):
                # Only after fresh receipt/lease verification and transcript
                # restoration; an untrusted request marker cannot take this path.
                restore_admission()

        async for event in processor_instance.run_recursion_loop(
            messages=messages,
            llm=llm,
            processor=processor,
            processor_config=processor_config,
            execution_logs=execution_logs,
            session_id_str=session_id_str,
            user_id_str=kwargs.get("user_id_str"),
            ai_instance_id_str=kwargs.get("ai_instance_id_str"),
            execution_id_str=execution_id_str,
            pipeline_state=pipeline_state,
            turn_id_str=kwargs.get("turn_id"),
            input_text=input_text,
            multimodal_content=kwargs.get("multimodal_content"),
            step=step,
            total_steps=total_steps,
            streaming_enabled=streaming_enabled,
            get_ai_response=get_ai_response,
            max_iterations=processor_config.get("max_iterations", 0),
            control_mode=kwargs.get("control_mode", "auto"),
            decision_timeout=kwargs.get("decision_timeout"),
            segment_recorder=segment_recorder,

            structured_hitl_resume=verified_structured_resume,
            unit_of_work=kwargs.get("unit_of_work"),
        ):
            yield event
