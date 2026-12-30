"""
Structured Output Execution Module

Handles the structured output execution mode for RecursionMixin.
This mode allows the LLM to generate structured JSON responses directly,
which are then parsed into segment events (text, visual_block, etc.).
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable
from datetime import datetime
from typing import Any, TypeAlias

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.enums import ChunkType, SegmentType
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.common.payload_text import coerce_payload_text
from kait_os_main.core.common.token_usage import extract_usage_from_metadata
from kait_os_main.core.execution.metering import metered_call
from kait_os_main.schemas.message import Message
from kait_os_main.core.llm_direct.schemas import UVIP_SEGMENTS_SCHEMA, get_schema
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)
StructuredEventPayload: TypeAlias = dict[str, Any]

# Providers report usage on its own chunk type mid-stream, not at the end. Observing
# it as it arrives is what lets a stream that ends early settle on what was actually
# used rather than on the reserved ceiling.
_USAGE_CHUNK_TYPES = frozenset(
    {ChunkType.RESPONSE_METADATA.value, ChunkType.USAGE_METADATA.value}
)


def validate_and_setup_structured_output(
    processor_config: dict[str, Any],
    llm: Any,
    processor: Any,
) -> bool:
    """
    Validates configuration and sets up structured output on the LLM if applicable.
    
    Args:
        processor_config: Processor configuration dictionary
        llm: LLM instance
        processor: Processor instance (for checking bounded tools)
        
    Returns:
        bool: True if Structured Output mode should be used, False otherwise.
        
    Raises:
        ValueError: If configuration is invalid (conflicting options).
    """
    # Provider Support Check
    has_method = hasattr(llm, "supports_structured_output")
    supports_result = llm.supports_structured_output() if has_method else False
    provider_supports = has_method and supports_result
    
    # Tool Binding Check
    config_tools = processor_config.get("tools") or processor_config.get("allowed_tools") or []
    has_tools_bound = bool(getattr(processor, "allowed_tools", None) or config_tools)

    # 1. Config Check
    use_structured_output_config = processor_config.get("use_structured_output")
    if use_structured_output_config is None:
        # Default to False unless explicitly requested.
        # This prevents accidental enforcement of JSON mode.
        use_structured_output_config = False

    # 2. Validation
    if use_structured_output_config is True:
        # Conflict with Tools
        if has_tools_bound:
            logger.warning("[StructuredOutput] Structured Output was requested but tools are present. Falling back to non-structured mode for compatibility.")
            return False

        # Provider Capability Missing
        if not provider_supports:
            logger.warning("[StructuredOutput] LLM provider does not support structured output. Falling back to non-structured mode.")
            return False

        logger.info("[StructuredOutput] 🎯 Structured Output explicitly enabled")
        
        # 3. Setup Schema
        structured_output_schema = processor_config.get("structured_output_schema", "uvip_segments")
        logger.info(f"[StructuredOutput] Enabling mode (schema={structured_output_schema})")
        
        try:
            schema = get_schema(structured_output_schema, strict=True)
            llm.set_response_schema(schema)
            logger.info(f"[StructuredOutput] Response schema set: {structured_output_schema}")
            return True
        except ValueError as e:
            logger.warning(f"[StructuredOutput] Schema not found: {e}, using default UVIP_SEGMENTS_SCHEMA")
            llm.set_response_schema(UVIP_SEGMENTS_SCHEMA)
            return True
            
    elif use_structured_output_config and not provider_supports:
        # Fallback logging
        logger.warning(
            "[StructuredOutput] LLM provider does not support structured output, falling back to tool calling mode"
        )
        return False
        
    return False


def parse_structured_response(response_content: str) -> list[dict[str, Any]]:
    """
    Structured Output JSON 응답을 파싱하여 segments 배열 반환

    Args:
        response_content: LLM 응답 (JSON 문자열)

    Returns:
        List[Dict]: segments 배열, 파싱 실패 시 단일 text segment
    """
    if not response_content:
        return []

    try:
        # JSON 파싱
        response_json = json.loads(response_content)

        # segments 배열 추출
        segments = response_json.get("segments", [])

        if not isinstance(segments, list):
            logger.warning(f"[StructuredOutput] 'segments' is not a list: {type(segments)}")
            return [{"type": "text", "content": response_content}]

        # 각 segment 유효성 검증
        valid_segments = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue

            seg_type = seg.get("type")
            if seg_type == "text":
                if seg.get("content"):
                    valid_segments.append(seg)
            elif seg_type == SegmentType.VISUAL_BLOCK.value:
                if seg.get("component") and seg.get("data"):
                    valid_segments.append(seg)
            else:
                # 알 수 없는 타입은 텍스트로 처리
                logger.warning(f"[StructuredOutput] Unknown segment type: {seg_type}")
                try:
                    seg_text = safe_json_dumps(seg, ensure_ascii=False)
                except Exception:
                    seg_text = coerce_payload_text(seg, default="[unserializable_segment]")
                valid_segments.append({"type": "text", "content": seg_text})

        logger.debug(f"[StructuredOutput] Parsed {len(valid_segments)} valid segments from response")
        return valid_segments

    except json.JSONDecodeError as e:
        logger.warning(f"[StructuredOutput] Failed to parse JSON response: {e}")
        # 파싱 실패 시 전체 응답을 단일 텍스트 segment로 처리
        return [{"type": "text", "content": response_content}]

    except Exception as e:
        logger.error(f"[StructuredOutput] Unexpected error parsing response: {e}")
        return [{"type": "text", "content": response_content}]


def _coerce_structured_response_content(response: Any) -> str:
    """
    Coerce provider response payload into parseable text without blind repr casting.
    """
    payload = response.content if hasattr(response, "content") else response
    if isinstance(payload, str):
        return payload
    if isinstance(payload, (dict, list)):
        extracted = extract_text(ensure_ucf(payload))
        if extracted:
            return extracted
        try:
            return safe_json_dumps(payload, ensure_ascii=False)
        except Exception:
            return coerce_payload_text(payload, default="")
    if payload is None:
        return ""
    return coerce_payload_text(payload, default="")


_STRUCTURED_OUTPUT_INSTRUCTION = """
## Response Format (IMPORTANT)

You MUST respond in the following JSON format with a "segments" array:

```json
{
  "segments": [
    {"type": "text", "content": "Your text response here..."},
    {
      "type": "visual_block",
      "component": "image_carousel",
      "title": "Title here",
      "data": {"items": [...], "aspect_ratio": "16:9"}
    },
    {"type": "text", "content": "More text after the visual..."}
  ]
}
```

### Available Visual Components:
- `image_carousel`: Display multiple images
  - data: `{"items": [{"kind": "visual_resource", "ref_type": "url", "value": "https://..."}], "aspect_ratio": "16:9"}`
- `data_table`: Display tabular data
  - data: `{"headers": [...], "rows": [[...]], "sortable": true}`
- `code_artifact`: Display code with syntax highlighting
  - data: `{"code": "...", "language": "python", "executable": false}`

### Rules:
1. ALWAYS use the segments array format
2. Use "text" type for regular responses
3. Use "visual_block" type ONLY when visual representation adds value
4. You can mix text and visual_block segments freely
"""


def _augment_structured_output_messages(messages: list[Message]) -> list[Message]:
    augmented_messages = list(messages)
    if augmented_messages and augmented_messages[0].role == "system":
        original_content = augmented_messages[0].content
        if isinstance(original_content, list):
            original_text = "".join(
                part.get("text", "")
                for part in original_content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        else:
            original_text = coerce_payload_text(original_content, default="")
        from dataclasses import replace

        augmented_messages[0] = replace(
            augmented_messages[0], content=original_text + "\n\n" + _STRUCTURED_OUTPUT_INSTRUCTION,
        )
        logger.info("[StructuredOutput] Augmented system prompt with Structured Output instruction")
        return augmented_messages

    augmented_messages.insert(0, Message.system(_STRUCTURED_OUTPUT_INSTRUCTION))
    logger.info("[StructuredOutput] Inserted new system message with Structured Output instruction")
    return augmented_messages


def _parallel_context_attacher(
    segment_recorder: Any | None,
) -> Callable[[StructuredEventPayload], StructuredEventPayload]:
    segment_context = getattr(segment_recorder, "segment_context", {}) if segment_recorder else {}
    group_id = segment_context.get("group_id")
    node_id = segment_context.get("node_id")

    def attach(payload: StructuredEventPayload) -> StructuredEventPayload:
        if group_id and "group_id" not in payload:
            payload["group_id"] = group_id
        if node_id and "node_id" not in payload:
            payload["node_id"] = node_id
        return payload

    return attach


async def run_structured_output_mode(
    messages: list[Message],
    llm: Any,
    processor: Any,
    processor_config: dict[str, Any],
    execution_logs: list[dict[str, Any]],
    session_id_str: str,
    step: int,
    total_steps: int,
    streaming_enabled: bool,
    get_ai_response: Callable, # Not strictly needed if llm is passed, but keeping interface
    segment_recorder: Any | None = None,
    runtime_processor: Any | None = None,
) -> AsyncGenerator[Any, None]:
    """
    Structured Output 모드 실행 (재귀 없이 단일 호출)

    LLM이 구조화된 JSON 응답을 반환하면, segments 배열을 파싱하여
    각 segment를 SSE 이벤트로 변환합니다.

    Yields:
        SSE 이벤트 또는 최종 결과 튜플 (final_output, tool_logs, state_dict)
    """
    logger.info("[StructuredOutput] 🎯 Starting Structured Output mode execution")

    from kait_os_main.core.execution.processor_types.llm.prompt_pin_refresh import PromptPinRefresh

    pin_refresh = getattr(get_ai_response, "_prompt_pin_refresh", None)
    if isinstance(pin_refresh, PromptPinRefresh):
        await pin_refresh.apply(runtime_processor, processor, messages, session_id_str)
        if any(getattr(message, "_pin_suffix", None) for message in messages):
            from kait_os_main.core.execution.processor_types.llm.provider_prompt_projection import (
                _build_provider_call_messages,
            )

            messages = await _build_provider_call_messages(messages=messages, processor_config=processor_config)
    augmented_messages = _augment_structured_output_messages(messages)

    # 상태 초기화 (재귀 없으므로 단순화)
    structured_state = {
        "mode": "structured_output",
        "session_id": session_id_str,
        "processor_name": processor.name if processor else "unknown",
        "started_at": datetime.now().isoformat(),
        "segments_count": 0,
        "text_segments": 0,
        "visual_block_segments": 0,
    }

    _attach_parallel_context = _parallel_context_attacher(segment_recorder)
    if streaming_enabled:
        yield safe_json_dumps(
            {"event": "structured_output_started", "data": _attach_parallel_context(structured_state)}
        )

    import time
    from dataclasses import replace
    from uuid import uuid4

    from kait_os_main.core.common.observability.cache_events import invocation, tag

    call_start = None
    observed = {}
    exhausted = False
    final_output = ""
    all_segments = []

    try:
        # 두 분기가 하나의 LLM 호출이므로 계측 창도 하나다. 여기서 나뉘면 같은 호출이
        # 모드에 따라 다르게 기록된다.
        async with metered_call(
            processor=processor,
            llm=llm,
            provider=processor_config.get("provider") if isinstance(processor_config, dict) else None,
            model=processor_config.get("model") if isinstance(processor_config, dict) else None,
            # 이 경로는 ContextBuilder trace를 받지 않는다. 견적의 입력 추정치만
            # 비는 것이고, 정산은 프로바이더가 보고한 실사용량으로 한다.
            prompt_tokens_estimate=0,
            step=step,
            logical_iteration=0,
        ) as metered:
            # This special branch bypasses execution_pipeline._get_ai_response.
            # Consume the same read-only per-invocation tail owner explicitly.
            if runtime_processor is not None:
                from kait_os_main.core.execution.processor_types.llm.execution_pipeline import (
                    DELEGATED_WORK_TAIL_RESERVE_TOKENS,
                    LLMExecutionPipelineService,
                )
                service = LLMExecutionPipelineService()
                augmented_messages = await service._with_delegated_work_tail(
                    processor_type=runtime_processor, messages=augmented_messages, session_id=session_id_str,
                    max_tokens=DELEGATED_WORK_TAIL_RESERVE_TOKENS,
                    model_name=processor_config.get("model"),
                    provider=processor_config.get("provider"),
                )
                if service._has_delegated_work_scope(runtime_processor, session_id_str):
                    from kait_os_main.core.common.token_usage import build_request_token_footprint
                    budget_owner = runtime_processor._token_budget_manager
                    limit = budget_owner.resolve_prompt_budget(processor_config)
                    footprint = await asyncio.to_thread(
                        build_request_token_footprint, llm, augmented_messages, model_name=processor_config.get("model"),
                        provider=processor_config.get("provider"), streaming=streaming_enabled,
                    )
                    from kait_os_main.core.common.token_usage import build_prompt_snapshot
                    snapshot = await asyncio.to_thread(
                        build_prompt_snapshot, messages=augmented_messages, model_name=processor_config.get("model") or "unknown",
                        request_footprint=footprint,
                    )
                    if isinstance(limit, int) and snapshot["total_tokens"] > limit:
                        raise ValueError("Structured-output delegated-work request exceeds prompt budget")
            if augmented_messages and hasattr(augmented_messages[-1], "_invocation_tail"):
                carrier = augmented_messages[-1]
                carrier._invocation_tail = replace(
                    carrier._invocation_tail, iteration=0, attempt=1, receipt=uuid4().hex,
                    processor=str(getattr(processor, "processor_id", "")),
                    graph_group=tag("group", _attach_parallel_context({}).get("group_id")),
                    branch=tag("branch", _attach_parallel_context({}).get("node_id")),
                )
            await metered.transport_started()
            call_start = time.time_ns() // 1_000_000
            # ✅ 스트리밍 모드: JSON 청크를 버퍼링 후 파싱
            if hasattr(llm, "astream") and streaming_enabled:
                json_buffer = ""

                async for chunk in llm.astream(augmented_messages):
                    if isinstance(chunk, dict):
                        chunk_type = chunk.get("type")
                        chunk_content = chunk.get("content", "")
                        if chunk.get("response_status"):
                            observed["response_status"] = chunk["response_status"]
                        if chunk.get("stream_error") or chunk_type in ("stream_error", "error"):
                            observed["stream_error"] = True

                        if chunk_type == ChunkType.CONTENT.value:
                            json_buffer += chunk_content
                            # [FIX] 스트리밍 토큰 즉시 전달 (빈 응답 방지 및 UX 개선)
                            if streaming_enabled:
                                yield safe_json_dumps(
                                    {
                                        "event": "llm_token",
                                        "data": _attach_parallel_context(
                                            {
                                                "content": chunk_content,
                                                "step": step,
                                                "is_partial": True,
                                            }
                                        ),
                                    }
                                )
                        elif chunk_type == ChunkType.THINKING.value:
                            yield safe_json_dumps(
                                {
                                    "event": "thinking",
                                    "data": _attach_parallel_context({"content": chunk_content}),
                                }
                            )
                        elif chunk_type in _USAGE_CHUNK_TYPES:
                            if isinstance(chunk.get("usage"), dict):
                                observed.update(usage=chunk["usage"], usage_reporting=chunk.get("usage_reporting"))
                            # 사용량은 스트림 도중에 온다. 즉시 partial로 넘겨야
                            # 중도에 끊긴 스트림도 상한이 아니라 관측치로 정산된다.
                            metered.observe_usage(
                                extract_usage_from_metadata(chunk), partial=True
                            )

                exhausted = True
                # 전체 버퍼 파싱
                all_segments = parse_structured_response(json_buffer)
                logger.debug(f"[StructuredOutput] Parsed {len(all_segments)} segments")
                final_output = json_buffer

            else:
                # ✅ 비스트리밍 모드: 단일 호출 후 파싱
                response = await llm.ainvoke(augmented_messages)
                exhausted = True
                observed = getattr(response, "metadata", None)
                metered.observe_usage(
                    extract_usage_from_metadata(getattr(response, "metadata", None))
                )
                response_content = _coerce_structured_response_content(response)

                all_segments = parse_structured_response(response_content)
                final_output = response_content

        # segments를 개별 SSE 이벤트로 변환
        structured_state["segments_count"] = len(all_segments)
        segment_updated = False

        for idx, segment in enumerate(all_segments):
            segment_type = segment.get("type", "text")

            if segment_type == "text":
                structured_state["text_segments"] += 1
                text_content = segment.get("content", "")

                if segment_recorder and hasattr(segment_recorder, "record_content"):
                    segment_recorder.record_content(
                        text_content,
                        processor_name=processor.name if processor else "unknown",
                        step=step,
                        iteration=0,
                    )
                    segment_updated = True

                if streaming_enabled:
                    yield safe_json_dumps(
                        {
                            "event": "llm_token",
                            "data": _attach_parallel_context(
                                {
                                    "content": text_content,
                                    "step": step,
                                    "segment_index": idx,
                                }
                            ),
                        }
                    )

            elif segment_type == SegmentType.VISUAL_BLOCK.value:
                structured_state["visual_block_segments"] += 1

                visual_block = {
                    "type": "visual_block",
                    "component": segment.get("component"),
                    "title": segment.get("title"),
                    "data": segment.get("data", {}),
                }

                if segment_recorder and hasattr(segment_recorder, "record_visual_block"):
                    segment_recorder.record_visual_block(
                        visual_block=visual_block,
                        processor_name=processor.name if processor else "unknown",
                        step=step,
                        iteration=0,
                    )
                    segment_updated = True

                if streaming_enabled:
                    yield safe_json_dumps(
                        {
                            "event": "visual_block",
                            "data": {
                                "visual_block": visual_block,
                                "step": step,
                                "segment_index": idx,
                            },
                        }
                    )

        # ✅ 2026 표준: 모든 segments 처리 후 한 번만 segment update
        if segment_updated and streaming_enabled and segment_recorder:
            if hasattr(segment_recorder, "cognitive_segments"):
                yield safe_json_dumps(
                    {
                        "event": "cognitive_segments_update",
                        "data": {"segments": segment_recorder.cognitive_segments},
                    }
                )

        # 완료 상태 업데이트
        structured_state["completed_at"] = datetime.now().isoformat()
        structured_state["status"] = "completed"

        logger.info(
            f"[StructuredOutput] ✅ Completed: "
            f"{structured_state['segments_count']} segments "
            f"({structured_state['text_segments']} text, "
            f"{structured_state['visual_block_segments']} visual_block)"
        )

    except asyncio.CancelledError:
        logger.info("[StructuredOutput] Execution cancelled")
        raise

    except Exception as e:
        error_message = extract_error_message(e)
        structured_state["status"] = "failed"
        structured_state["error"] = error_message
        logger.error("[StructuredOutput] ❌ Failed: %s", error_message, exc_info=True)

        if streaming_enabled:
            yield safe_json_dumps(
                {"event": "structured_output_error", "data": _attach_parallel_context({"error": error_message})}
            )

        # 에러 시 원시 응답을 텍스트로 처리
        if final_output:
            all_segments = [{"type": "text", "content": final_output}]

    finally:
        if call_start is not None:
            invocation(augmented_messages, processor, processor_config.get("provider"), processor_config.get("model"),
                       0, observed, started=call_start, completed=exhausted, mode="structured")
        if streaming_enabled:
            yield safe_json_dumps(
                {"event": "structured_output_finished", "data": _attach_parallel_context(structured_state)}
            )

    # 최종 결과 반환 (RecursionMixin 인터페이스와 호환)
    # final_output은 파싱된 텍스트 세그먼트들을 결합
    text_output = "\n".join(seg.get("content", "") for seg in all_segments if seg.get("type") == "text")

    yield (text_output or final_output, [], structured_state)
