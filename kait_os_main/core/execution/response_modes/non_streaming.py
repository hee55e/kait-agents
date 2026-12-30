"""
Non-Streaming Response Handler - 비스트리밍 응답 처리
"""

import copy
import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text, extract_thinking_text
from kait_os_main.core.common.metadata_persistence import project_turn_message_metadata
from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    normalize_request_conditions,
)
from kait_os_main.core.common.token_usage import (
    build_token_grid_payload,
    build_token_usage_payload,
    extract_usage_from_metadata,
)
from kait_os_main.core.execution.metering import metered_call, prompt_tokens_estimate
from kait_os_main.core.execution.response_modes.exceptions import (
    NoFinalResponseTokenError,
    has_final_assistant_output_content,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.sse_helper import SSEHelper

logger = logging.getLogger(__name__)

def _is_provider_pause_turn(metadata: dict[str, Any] | None) -> bool:
    if not isinstance(metadata, dict):
        return False
    return str(metadata.get("stop_reason") or "").strip() == "pause_turn"


class NonStreamingHandler:
    """비스트리밍 응답 처리 핸들러"""

    def __init__(self):
        self.sse = SSEHelper()

    async def process_non_streaming_response(
        self,
        llm: Any,
        messages: list[Message],
        processor: Any,
        step: int,
        total_steps: int,
        iteration: int,
        execution_logs: list[dict],
        current_turn_messages: list[Message],
        session_id_str: str,
        save_execution_log_callback: Any,
        debug_messages: bool = False,
        prompt_snapshot: dict[str, Any] | None = None,
        context_token_trace: dict[str, Any] | None = None,
        tool_binding_trace: dict[str, Any] | None = None,
        overflow_recovery_mode: str | None = None,
        provider: str | None = None,
        model_name: str | None = None,
    ):
        """
        비스트리밍 응답 처리 (Generator)

        Args:
            llm: LLM 인스턴스
            messages: 메시지 리스트
            processor: 프로세서 유닛
            step: 현재 스텝
            total_steps: 전체 스텝
            iteration: 반복 횟수
            execution_logs: 실행 로그 리스트
            current_turn_messages: 현재 턴 assistant 메시지 리스트
            session_id_str: 세션 ID 문자열
            save_execution_log_callback: 실행 로그 저장 콜백

        Yields:
            SSE 이벤트들 및 마지막에 결과 데이터
        """
        logger.info(f"[NonStreamingHandler] Non-streaming call to LLM for {processor.name}")
        if debug_messages:
            logger.info(
                "[NonStreamingHandler][Debug] model_call messages=%s",
                len(messages) if isinstance(messages, list) else 0,
            )

        # 프로세서 시작 이벤트 전송 - GraphExecutor에서 이미 전송하므로 주석 처리
        # yield self.sse.create_event("processor_start", {
        #     "step": step,
        #     "total_steps": total_steps,
        #     "processor_name": processor.name,
        #     "processor_description": processor.description,
        #     "is_final": step == total_steps
        # })

        # LLM 호출 — 금액 수명주기 안에서. 블록을 빠져나가는 순간 정산되므로,
        # usage를 관측한 직후에 닫고 이후 SSE yield는 블록 밖에 둔다.
        async with metered_call(
            processor=processor,
            llm=llm,
            provider=provider,
            model=model_name,
            prompt_tokens_estimate=prompt_tokens_estimate(context_token_trace),
            step=step,
            logical_iteration=iteration,
        ) as metered:
            await metered.transport_started()
            import time

            from kait_os_main.core.common.observability.cache_events import invocation

            call_start = time.time_ns() // 1_000_000
            ai_message = None
            try:
                ai_message = await llm.ainvoke(messages)
            finally:
                invocation(messages, processor, provider, model_name, iteration, getattr(ai_message, "metadata", None),
                           started=call_start, completed=ai_message is not None, mode="invoke")

            metadata_payload: dict[str, Any] = {}
            if hasattr(ai_message, "metadata") and isinstance(ai_message.metadata, dict):
                metadata_payload = dict(ai_message.metadata)

            normalized_usage = extract_usage_from_metadata(metadata_payload)
            metered.observe_usage(normalized_usage, response_model=model_name)

        # Providers may return plain-string content without constructing Message.
        # Use the same canonical boundary as persistence before reading parts.
        ai_message.content = ensure_ucf(ai_message.content)
        ai_text = extract_text(ai_message.content)

        reasoning_text = extract_thinking_text(ai_message.content)

        if normalized_usage:
            metadata_payload["usage"] = normalized_usage
        tool_context_trace = metadata_payload.get("tool_context_trace")
        # Re-filter by the serving provider: the observation vocabulary is
        # per-provider, so a key from another provider is not a verdict about this one.
        request_conditions = normalize_request_conditions(
            metadata_payload.get("request_pricing_conditions"),
            provider=provider,
        )
        token_usage = build_token_usage_payload(
            usage=normalized_usage or None,
            iteration=iteration,
            prompt_snapshot=prompt_snapshot,
            context_token_trace=context_token_trace,
            tool_binding_trace=tool_binding_trace,
            tool_context_trace=tool_context_trace if isinstance(tool_context_trace, dict) else None,
            overflow_recovery_mode=overflow_recovery_mode,
            request_conditions=request_conditions or None,
        )
        if token_usage:
            metadata_payload["token_usage"] = token_usage
        billing_payload = build_token_billing_payload(
            usage=normalized_usage or None,
            token_usage=token_usage,
            provider=provider,
            model_name=model_name,
            scope="response",
        )
        if isinstance(billing_payload, dict):
            metadata_payload["billing"] = billing_payload

        if reasoning_text:
            yield self.sse.reasoning_start(step=step)
            # One non-streaming call returns the whole reasoning block for this
            # recursion round. Declaring it as a snapshot + new item keeps a
            # later round's reasoning from being merged into this round's block.
            yield self.sse.thinking(content=reasoning_text, step=step, snapshot=True)
            yield self.sse.reasoning_end(step=step)

        # tool_calls 처리
        raw_tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []
        # None 체크 추가
        if raw_tool_calls is None:
            raw_tool_calls = []
        tool_calls = []
        for tc in raw_tool_calls:
            if tc and tc.get("name"):
                tool_calls.append(tc)
            else:
                logger.warning(f"[NonStreamingHandler] Filtered out empty tool call: {tc}")

        if (
            step == total_steps
            and not str(ai_text or "").strip()
            and not tool_calls
            and not _is_provider_pause_turn(metadata_payload)
            and not has_final_assistant_output_content(getattr(ai_message, "content", None))
        ):
            raise NoFinalResponseTokenError(
                diagnostics={
                    "processor_name": processor.name if processor else None,
                    "step": step,
                    "total_steps": total_steps,
                    "iteration": iteration,
                    "metadata_keys": sorted(str(key) for key in metadata_payload.keys()),
                    "mode": "non_streaming",
                },
            )

        ai_message.metadata = project_turn_message_metadata(metadata_payload)

        # 비스트리밍: 전체 응답을 한번에 전송
        if ai_text:
            # 텍스트 내용 추출 (멀티모달 처리)
            text_content = self._extract_text_content(ai_text)

            if text_content:
                # [PROTOCOL] delta 프로토콜 사용 (StreamingHandler와 동일)
                yield self.sse.create_event(
                    "llm_token",
                    {"step": step, "processor_name": processor.name, "delta": {"type": "text", "text": text_content}},
                )

                if step == total_steps:
                    yield self.sse.create_event("final_chunk", {"delta": {"type": "text", "text": text_content}})

        response_events = metadata_payload.get("response_events") if metadata_payload else None
        if isinstance(response_events, list):
            for response_event in response_events:
                if not isinstance(response_event, dict):
                    continue
                event_type = response_event.get("type")
                data = response_event.get("data")
                if isinstance(event_type, str) and event_type:
                    yield self.sse.create_event(event_type, data if data is not None else {})

        # ✅ Provider-neutral native tool events
        native_tools = metadata_payload.get("native_tools") if metadata_payload else None
        if native_tools:
            for tool_event in native_tools:
                event_type = tool_event.get("type", "native_tool_call")
                yield self.sse.create_event(
                    event_type,
                    {
                        "step": step,
                        "processor_name": processor.name,
                        "tool_name": tool_event.get("tool_name"),
                        "provider": tool_event.get("provider"),
                        "data": tool_event.get("data", {}),
                        **({"tool_call_id": tool_event.get("tool_call_id")} if tool_event.get("tool_call_id") else {}),
                    },
                )

        if normalized_usage or token_usage:
            usage_payload: dict[str, Any] = {
                "step": step,
                "processor_name": processor.name,
            }
            if normalized_usage:
                usage_payload["usage"] = normalized_usage
            if token_usage:
                usage_payload["token_usage"] = token_usage
            if isinstance(billing_payload, dict):
                usage_payload["billing"] = billing_payload
            yield self.sse.create_event("token_usage", usage_payload)
            if token_usage:
                token_grid_payload = build_token_grid_payload(
                    token_usage,
                    step=step,
                    processor_name=processor.name,
                )
                if token_grid_payload:
                    yield self.sse.create_event("token_grid_update", token_grid_payload)

        # 프로세서 종료 이벤트 (중간 프로세서만)
        if step < total_steps:
            yield self.sse.create_event("processor_end", {"step": step, "processor_name": processor.name})

        # AI 응답을 execution_logs에 추가
        await self._save_ai_response(
            ai_message=ai_message,
            ai_text=ai_text,
            tool_calls=tool_calls,
            processor=processor,
            step=step,
            total_steps=total_steps,
            iteration=iteration,
            execution_logs=execution_logs,
            current_turn_messages=current_turn_messages,
            session_id_str=session_id_str,
            save_execution_log_callback=save_execution_log_callback,
            metadata=getattr(ai_message, "metadata", None) if ai_message is not None else None,
        )

        # 마지막에 결과 데이터를 yield (tuple 형식으로)
        yield (ai_message, ai_text, tool_calls)

    def _extract_text_content(self, ai_text: Any) -> str:
        """멀티모달 컨텐츠에서 텍스트 추출"""
        text_content = ""
        if isinstance(ai_text, str):
            text_content = ai_text
        elif isinstance(ai_text, list):
            for part in ai_text:
                if isinstance(part, dict) and part.get("type") == "text":
                    text_content += part.get("text", "")
        return text_content

    async def _save_ai_response(
        self,
        ai_message: Any,
        ai_text: Any,
        tool_calls: list[dict],
        processor: Any,
        step: int,
        total_steps: int,
        iteration: int,
        execution_logs: list[dict],
        current_turn_messages: list[Message],
        session_id_str: str,
        save_execution_log_callback: Any,
        metadata: dict | None = None,
    ):
        """AI 응답을 로그에 저장"""
        if ai_text or ai_message:
            # AI 메시지의 content 확인 (멀티모달 여부)
            content_to_save = None
            text_summary = ""

            from kait_os_main.core.execution.processor_types.llm.tool_fold import (
                folded_tool_names,
                sanitize_fold_content_for_observability,
                sanitize_fold_tool_call_for_observability,
                sanitize_tool_fold_value_for_observability,
            )

            fold_names = folded_tool_names(processor)
            if ai_message and hasattr(ai_message, "content"):
                raw_content = ensure_ucf(ai_message.content)
            else:
                raw_content = ensure_ucf(ai_text)
            content_to_save = sanitize_fold_content_for_observability(
                raw_content,
                folded_names=fold_names,
            )
            projected_tool_calls = [
                sanitize_fold_tool_call_for_observability(call, folded_names=fold_names)
                for call in (tool_calls or [])
            ]
            projected_metadata = sanitize_tool_fold_value_for_observability(metadata)
            text_summary = extract_text(content_to_save)

            log_entry = {
                "tool_name": "_ai_response",
                "output_summary": text_summary,  # 항상 string
                "content": content_to_save,
                "is_ai_response": True,
                "timestamp": datetime.now().isoformat(),
                "iteration": iteration,
                "has_tool_calls": bool(tool_calls),
                "processor_name": processor.name,
                "step": step,
                "total_steps": total_steps,
            }
            if projected_metadata:
                log_entry["metadata"] = projected_metadata
            execution_logs.append(log_entry)

            # 현재 턴의 응답 추적에도 추가
            current_turn_messages.append(
                Message.assistant(
                    content=copy.deepcopy(content_to_save),
                    tool_calls=copy.deepcopy(projected_tool_calls) if projected_tool_calls else None,
                    metadata=(
                        copy.deepcopy(projected_metadata)
                        if isinstance(projected_metadata, dict)
                        else None
                    ),
                )
            )

            # 멀티모달일 때도 안전하게 길이 계산
            text_length = len(text_summary)

            logger.info(
                f"[NonStreamingHandler] Saved AI response to execution_logs: iteration={iteration}, has_tools={bool(tool_calls)}, length={text_length}"
            )
            logger.info(f"[NonStreamingHandler] Current turn has {len(current_turn_messages)} assistant messages so far")

            # 메모리에 저장
            await save_execution_log_callback(log_entry, session_id_str)
