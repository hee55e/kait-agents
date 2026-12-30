# 파일명: core/openai_compat/response_converter.py
"""
KAIT → OpenAI 응답 변환기

KAIT SSE 이벤트를 OpenAI API 형식으로 변환합니다.
"""

import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.events import EventType
from kait_os_main.schemas.openai_compat import OpenAIChatResponse, OpenAIChoice, OpenAIMessage, OpenAIToolCall, OpenAIUsage

logger = logging.getLogger(__name__)

_WRAPPER_KEYS = {"event", "type", "data", "id", "retry"}
_TOKEN_EVENT_TYPES = {
    EventType.LLM_TOKEN.value,
    EventType.CONTENT_CHUNK.value,
    "content",
    "intermediate_token",
    EventType.FINAL_CHUNK.value,
}
_SNAPSHOT_TOKEN_EVENT_TYPES = {
    EventType.CONTENT_CHUNK.value,
    "content",
    EventType.FINAL_CHUNK.value,
}
_FINAL_EVENT_TYPES = {
    EventType.PIPELINE_END.value,
    "pipeline_complete",
    "final_response",
    EventType.PIPELINE_INTERRUPTED.value,
}


def generate_response_id() -> str:
    """OpenAI 스타일 응답 ID 생성"""
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"


def format_openai_stream_chunk(chunk_data: dict[str, Any]) -> str:
    """
    OpenAI 스트리밍 형식으로 포맷

    Args:
        chunk_data: 청크 데이터

    Returns:
        "data: {json}\n\n" 형식의 문자열
    """
    return f"data: {json.dumps(chunk_data, ensure_ascii=False)}\n\n"


def parse_kait_stream_event(raw_event: Any) -> tuple[str, dict[str, Any]]:
    """KAIT 스트림 이벤트를 event/data 페이로드로 정규화한다."""
    parsed: dict[str, Any] | None = None

    if isinstance(raw_event, dict):
        parsed = raw_event
    elif isinstance(raw_event, str):
        payload = raw_event.strip()
        if not payload:
            return "", {}
        if payload.startswith("data:"):
            payload = payload[5:].strip()
        if not payload or payload == "[DONE]":
            return "", {}
        try:
            candidate = json.loads(payload)
        except json.JSONDecodeError:
            return "", {}
        if isinstance(candidate, dict):
            parsed = candidate
    else:
        return "", {}

    if not parsed:
        return "", {}

    event_type = str(parsed.get("event") or parsed.get("type") or "").strip()
    if not event_type:
        return "", {}

    data = parsed.get("data")
    payload = dict(data) if isinstance(data, dict) else {}

    for key, value in parsed.items():
        if key in _WRAPPER_KEYS:
            continue
        payload.setdefault(key, value)

    return event_type, payload


def extract_kait_token_text(data: dict[str, Any]) -> str:
    """토큰 이벤트에서 텍스트를 추출한다."""
    delta = data.get("delta")
    if isinstance(delta, dict):
        delta_text = delta.get("text")
        if isinstance(delta_text, str) and delta_text:
            return delta_text
        delta_content = delta.get("content")
        if isinstance(delta_content, str) and delta_content:
            return delta_content
    elif isinstance(delta, str) and delta:
        return delta

    for key in ("text", "content", "token"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def extract_kait_final_text(data: dict[str, Any]) -> str:
    """종료 이벤트에서 최종 텍스트를 추출한다."""
    for key in ("final_response", "ui_stream", "content", "text"):
        value = data.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, str):
            return value
        try:
            extracted = extract_text(ensure_ucf(value)).strip()
            if extracted:
                return extracted
        except Exception:
            continue
    return ""


def _extract_suffix_delta(existing: str, target: str) -> str:
    if not existing:
        return target
    if target.startswith(existing):
        return target[len(existing) :]
    return ""


def merge_kait_token_delta(accumulated: str, incoming: str, *, event_type: str) -> tuple[str, str]:
    """토큰/스냅샷 이벤트를 중복 없이 누적하고 실제 델타만 반환한다."""
    if not incoming:
        return accumulated, ""

    if event_type not in _SNAPSHOT_TOKEN_EVENT_TYPES:
        return accumulated + incoming, incoming

    if not accumulated:
        return incoming, incoming

    if incoming.startswith(accumulated):
        suffix = incoming[len(accumulated) :]
        return incoming, suffix

    if accumulated.startswith(incoming):
        return accumulated, ""

    # 예상치 못한 형태(부분 재작성 등)는 보수적으로 append 처리한다.
    return accumulated + incoming, incoming


async def kait_to_openai_stream(
    kait_events: AsyncGenerator[Any, None], model_name: str
) -> AsyncGenerator[str, None]:
    """
    KAIT SSE 이벤트 스트림 → OpenAI 스트리밍 형식 변환

    Args:
        kait_events: KAIT의 SSE 이벤트 제너레이터
        model_name: 모델명 (AI Instance 이름)

    Yields:
        OpenAI 스트리밍 형식 문자열
    """
    response_id = generate_response_id()
    created_timestamp = int(time.time())

    accumulated_content = ""
    accumulated_tool_calls: list[dict] = []
    current_tool_call_index = -1
    has_stream_tokens = False
    terminal_emitted = False

    logger.debug(f"Starting OpenAI stream conversion: response_id={response_id}")

    try:
        async for event in kait_events:
            event_type, data = parse_kait_stream_event(event)
            if not event_type:
                continue

            # 1. 토큰 스트리밍
            if event_type in _TOKEN_EVENT_TYPES:
                if event_type == EventType.FINAL_CHUNK.value and has_stream_tokens:
                    continue

                chunk_text = extract_kait_token_text(data)
                accumulated_content, emit_text = merge_kait_token_delta(
                    accumulated_content,
                    chunk_text,
                    event_type=event_type,
                )
                if emit_text:
                    if event_type != EventType.FINAL_CHUNK.value:
                        has_stream_tokens = True

                    # OpenAI 청크 생성
                    chunk = {
                        "id": response_id,
                        "object": "chat.completion.chunk",
                        "created": created_timestamp,
                        "model": model_name,
                        "choices": [{"index": 0, "delta": {"content": emit_text}, "finish_reason": None}],
                    }

                    yield format_openai_stream_chunk(chunk)

            # 2. 도구 호출 시작
            elif event_type == EventType.TOOL_CALL.value:
                current_tool_call_index += 1

                tool_call_data = {
                    "id": data.get("tool_call_id", f"call_{uuid.uuid4().hex[:24]}"),
                    "type": "function",
                    "function": {"name": data.get("name") or data.get("tool_name") or "", "arguments": ""},
                }

                accumulated_tool_calls.append(tool_call_data)

                # 도구 호출 시작 청크
                chunk = {
                    "id": response_id,
                    "object": "chat.completion.chunk",
                    "created": created_timestamp,
                    "model": model_name,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": current_tool_call_index,
                                        "id": tool_call_data["id"],
                                        "type": "function",
                                        "function": {"name": tool_call_data["function"]["name"], "arguments": ""},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                }

                yield format_openai_stream_chunk(chunk)

            # 3. 도구 호출 인자 (스트리밍)
            elif event_type == "tool_call_arguments":
                if current_tool_call_index >= 0:
                    args_chunk = data.get("arguments", "")
                    accumulated_tool_calls[current_tool_call_index]["function"]["arguments"] += args_chunk

                    chunk = {
                        "id": response_id,
                        "object": "chat.completion.chunk",
                        "created": created_timestamp,
                        "model": model_name,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {"index": current_tool_call_index, "function": {"arguments": args_chunk}}
                                    ]
                                },
                                "finish_reason": None,
                            }
                        ],
                    }

                    yield format_openai_stream_chunk(chunk)

            # 4. 최종 응답 (finish_reason 포함)
            elif event_type in _FINAL_EVENT_TYPES:
                final_text = extract_kait_final_text(data)
                if final_text:
                    if not accumulated_content:
                        accumulated_content = final_text
                        chunk = {
                            "id": response_id,
                            "object": "chat.completion.chunk",
                            "created": created_timestamp,
                            "model": model_name,
                            "choices": [{"index": 0, "delta": {"content": final_text}, "finish_reason": None}],
                        }
                        yield format_openai_stream_chunk(chunk)
                    elif len(final_text) > len(accumulated_content):
                        suffix = _extract_suffix_delta(accumulated_content, final_text)
                        if suffix:
                            accumulated_content += suffix
                            chunk = {
                                "id": response_id,
                                "object": "chat.completion.chunk",
                                "created": created_timestamp,
                                "model": model_name,
                                "choices": [{"index": 0, "delta": {"content": suffix}, "finish_reason": None}],
                            }
                            yield format_openai_stream_chunk(chunk)

                finish_reason = "tool_calls" if accumulated_tool_calls and not accumulated_content.strip() else "stop"

                # 최종 청크
                chunk = {
                    "id": response_id,
                    "object": "chat.completion.chunk",
                    "created": created_timestamp,
                    "model": model_name,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                }

                yield format_openai_stream_chunk(chunk)

                # 스트림 종료
                yield "data: [DONE]\n\n"
                terminal_emitted = True
                break

            # 5. 에러 처리
            elif event_type == EventType.ERROR.value:
                error_message = data.get("message", "Unknown error")
                logger.error(f"Error in KAIT stream: {error_message}")

                # OpenAI는 스트리밍 중 에러를 JSON으로 반환하지 않음
                # 대신 [DONE] 전에 에러 메시지를 텍스트로 전송
                error_chunk = {
                    "id": response_id,
                    "object": "chat.completion.chunk",
                    "created": created_timestamp,
                    "model": model_name,
                    "choices": [
                        {"index": 0, "delta": {"content": f"\n\n[Error: {error_message}]"}, "finish_reason": "stop"}
                    ],
                }

                yield format_openai_stream_chunk(error_chunk)
                yield "data: [DONE]\n\n"
                terminal_emitted = True
                break

            # 기타 이벤트는 무시 (OpenAI API에 해당 개념 없음)
            # processor_start, processor_end, thinking 등

    except Exception as e:
        logger.exception(f"Error converting KAIT stream to OpenAI format: {e}")
        # 에러 발생 시 스트림 종료
        yield "data: [DONE]\n\n"
        terminal_emitted = True

    if not terminal_emitted:
        finish_reason = "tool_calls" if accumulated_tool_calls and not accumulated_content.strip() else "stop"
        chunk = {
            "id": response_id,
            "object": "chat.completion.chunk",
            "created": created_timestamp,
            "model": model_name,
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
        }
        yield format_openai_stream_chunk(chunk)
        yield "data: [DONE]\n\n"


async def kait_to_openai_response(kait_result: dict[str, Any], model_name: str) -> OpenAIChatResponse:
    """
    KAIT 비스트리밍 응답 → OpenAI 형식 변환

    Args:
        kait_result: KAIT의 최종 응답
        model_name: 모델명

    Returns:
        OpenAIChatResponse 객체
    """
    response_id = generate_response_id()
    created_timestamp = int(time.time())

    # 응답 내용 추출
    content = kait_result.get("final_response", "")
    tool_calls = kait_result.get("tool_calls", [])

    # OpenAI 형식으로 변환
    message = OpenAIMessage(
        role="assistant",
        content=content if not tool_calls else None,
        tool_calls=[
            OpenAIToolCall(
                id=tc.get("id", f"call_{uuid.uuid4().hex[:24]}"),
                type="function",
                function={"name": tc.get("name"), "arguments": tc.get("arguments")},
            )
            for tc in tool_calls
        ]
        if tool_calls
        else None,
    )

    choice = OpenAIChoice(index=0, message=message, finish_reason="tool_calls" if tool_calls else "stop")

    # 토큰 사용량 (선택적)
    usage = None
    if "usage" in kait_result:
        usage_payload = kait_result["usage"] or {}
        prompt_tokens = int(usage_payload.get("prompt_tokens") or usage_payload.get("input_tokens") or 0)
        completion_tokens = int(
            usage_payload.get("completion_tokens") or usage_payload.get("output_tokens") or 0
        )
        total_tokens = int(usage_payload.get("total_tokens") or (prompt_tokens + completion_tokens))
        usage = OpenAIUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

    return OpenAIChatResponse(
        id=response_id,
        object="chat.completion",
        created=created_timestamp,
        model=model_name,
        choices=[choice],
        usage=usage,
    )
