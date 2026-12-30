"""Tail/finalization and persistence helpers for StreamingHandler."""

from __future__ import annotations

import copy
import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_LOG_KEY,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import ensure_ucf, extract_text, to_content_parts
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
from kait_os_main.core.runtime.service_ports import (
    build_canonical_turn_transcript as build_runtime_canonical_turn_transcript,
    resolve_assistant_content_from_canonical_turn_transcript,
)
from kait_os_main.core.execution.response_modes.exceptions import (
    NoFinalResponseTokenError,
    has_final_assistant_output_content,
    has_final_assistant_output_segments,
)

from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_owned_snapshot, to_bounded_json_compatible

from ..core.constants import (
    _CHUNK_TEXT,
    _SEGMENT_TOOL_CALL,
    _SSE_TOKEN_GRID_UPDATE,
)

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")

def _has_non_tool_use_assistant_content(value: Any) -> bool:
    normalized = ensure_ucf(value)
    if isinstance(normalized, str):
        return bool(normalized.strip())

    has_parts = False
    for part in to_content_parts(normalized):
        if not isinstance(part, dict):
            continue
        has_parts = True
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "tool_use":
            continue
        if part_type == "text":
            if extract_text(part.get("text")).strip():
                return True
            continue
        return True
    return False if has_parts else False


def _is_provider_pause_turn(metadata: object) -> bool:
    if not isinstance(metadata, dict):
        return False
    return str(metadata.get("stop_reason") or "").strip() == "pause_turn"


class StreamingPersistenceMixin:
    async def _yield_streaming_tail(
        self,
        *,
        gathered: dict[str, Any],
        current_content_segment: dict[str, Any] | None,
        processor: Any,
        step: int,
        total_steps: int,
        iteration: int,
        execution_logs: list[dict],
        current_turn_messages: list[Message],
        session_id_str: str,
        save_execution_log_callback: Any,
        prompt_snapshot: dict[str, Any] | None = None,
        context_token_trace: dict[str, Any] | None = None,
        tool_binding_trace: dict[str, Any] | None = None,
        response_segment_start_index: int,
    ):
        """스트리밍 루프 종료 후 최종 이벤트/메시지 저장을 처리."""
        from .finalize import (
            build_combined_metadata,
            close_open_tail_segments,
            extract_ai_text_from_content_parts,
            split_valid_tool_calls,
        )

        ai_text = extract_ai_text_from_content_parts(gathered["content"], text_chunk_type=_CHUNK_TEXT)
        if not isinstance(response_segment_start_index, int):
            raise TypeError("response_segment_start_index must be an integer")
        if response_segment_start_index < 0 or response_segment_start_index > len(self.cognitive_segments):
            raise ValueError("response_segment_start_index is outside the turn segment range")
        current_response_segments = self.cognitive_segments[response_segment_start_index:]

        raw_tool_calls = gathered.get("tool_calls", [])
        tool_calls, filtered_tool_calls = split_valid_tool_calls(raw_tool_calls)
        for tc in filtered_tool_calls:
            logger.warning("[StreamingHandler] Filtered out empty tool call: %s", tc)

        combined_metadata = build_combined_metadata(
            metadata_payload=gathered.get("metadata") or {},
        )

        if self.cognitive_segments:
            close_open_tail_segments(
                current_content_segment=current_content_segment,
            )
            self._apply_segment_context(self.cognitive_segments)

            logger.info(
                "[StreamingHandler] ✅ Collected %d cognitive segments for processor: %s",
                len(self.cognitive_segments),
                processor.name if processor else "unknown",
            )
            logger.info(
                "[StreamingHandler] 📋 Segment types: %s",
                [seg.get("type", "unknown") for seg in self.cognitive_segments],
            )
            tool_segments = [seg for seg in self.cognitive_segments if seg.get("type") == _SEGMENT_TOOL_CALL]
            logger.info("[StreamingHandler] 🔧 Tool segments: %d", len(tool_segments))
            for i, seg in enumerate(tool_segments):
                logger.debug(
                    "[StreamingHandler] Tool segment %d: name=%s, has_result=%s",
                    i,
                    seg.get("tool_name"),
                    seg.get("result") is not None,
                )

        if self.response_metadata:
            for key, value in self.response_metadata.items():
                if key not in combined_metadata:
                    if key == "anthropic_assistant_blocks" and isinstance(value, list):
                        # Replay content is not a diagnostic preview. Clone or fail.
                        combined_metadata[key] = clone_owned_snapshot(value)
                        continue
                    combined_metadata[key] = to_bounded_json_compatible(
                        value,
                        max_depth=24,
                        max_items=1024,
                        max_string_length=50000,
                    )
            logger.info(
                "[StreamingHandler] ✅ Added flattened response metadata to message: %s",
                list(self.response_metadata.keys()),
            )

        final_content = gathered["content"]
        stream_error = combined_metadata.get("stream_error")
        has_stream_error = isinstance(stream_error, dict) and bool(stream_error)
        if (
            step == total_steps
            and not str(ai_text or "").strip()
            and not tool_calls
            and not has_stream_error
            and not _is_provider_pause_turn(combined_metadata)
            and not has_final_assistant_output_content(final_content)
            and not has_final_assistant_output_segments(current_response_segments)
        ):
            no_final_diagnostics = {
                "processor_name": processor.name if processor else None,
                "step": step,
                "total_steps": total_steps,
                "iteration": iteration,
                "content_part_count": len(final_content) if isinstance(final_content, list) else 0,
                "cognitive_segment_count": len(current_response_segments),
                "cognitive_segment_types": [
                    segment.get("type")
                    for segment in current_response_segments
                    if isinstance(segment, dict)
                ],
                "metadata_keys": sorted(str(key) for key in combined_metadata.keys()),
                "stream_error": combined_metadata.get("stream_error"),
            }
            for key in ("openai_response_id", "response_status", "request_id", "retry_provenance"):
                if combined_metadata.get(key) is not None:
                    no_final_diagnostics[key] = copy.deepcopy(combined_metadata.get(key))
            raise NoFinalResponseTokenError(diagnostics=no_final_diagnostics)

        usage_totals = extract_usage_from_metadata(combined_metadata)

        tool_context_trace = combined_metadata.get("tool_context_trace")
        # Re-filter by the provider that actually served this response: the observation
        # vocabulary is per-provider, so a key left over from another provider in the
        # same turn must not be read as a verdict about this one.
        request_conditions = normalize_request_conditions(
            combined_metadata.get("request_pricing_conditions"),
            provider=self._active_provider,
        )
        token_usage = build_token_usage_payload(
            usage=usage_totals or None,
            iteration=iteration,
            prompt_snapshot=prompt_snapshot,
            context_token_trace=context_token_trace,
            tool_binding_trace=tool_binding_trace,
            tool_context_trace=tool_context_trace if isinstance(tool_context_trace, dict) else None,
            overflow_recovery_mode=self._active_overflow_recovery_mode,
            request_conditions=request_conditions or None,
        )
        if token_usage:
            combined_metadata["token_usage"] = token_usage
            billing_payload = build_token_billing_payload(
                usage=usage_totals or None,
                token_usage=token_usage,
                provider=self._active_provider,
                model_name=self._active_model_name,
                scope="response",
            )
            if isinstance(billing_payload, dict):
                combined_metadata["billing"] = billing_payload
            token_grid_payload = build_token_grid_payload(
                token_usage,
                step=step,
                processor_name=processor.name if processor else None,
            )
            if token_grid_payload:
                yield self.sse.create_event(
                    _SSE_TOKEN_GRID_UPDATE,
                    self._attach_parallel_context(token_grid_payload),
                )

        combined_metadata = with_materialized_cognitive_segments(
            combined_metadata,
            log_entries=combined_metadata.get(COGNITIVE_SEGMENTS_LOG_KEY),
            fallback_segments=self.cognitive_segments if self.cognitive_segments else None,
        )

        final_content = gathered["content"]
        synthesized_transcript = None
        if final_content in (None, "", []):
            synthesized_transcript = build_runtime_canonical_turn_transcript(
                assistant_output=final_content,
                cognitive_segments=current_response_segments,
                existing_canonical_turn_transcript=None,
            )
            if synthesized_transcript:
                synthesized_content = resolve_assistant_content_from_canonical_turn_transcript(
                    canonical_turn_transcript=synthesized_transcript,
                    fallback_content=final_content,
                )
                if _has_non_tool_use_assistant_content(synthesized_content):
                    final_content = synthesized_content

        preserved_assistant_blocks = combined_metadata.get("anthropic_assistant_blocks")
        if isinstance(preserved_assistant_blocks, list) and preserved_assistant_blocks:
            # Anthropic extended thinking/tool_use 원형 블록을 우선 저장하여
            # 다음 턴 tool_result 호출 시 서명/블록 순서를 그대로 재주입한다.
            final_content = preserved_assistant_blocks

        persisted_metadata = project_turn_message_metadata(combined_metadata)

        ai_message = Message(
            role="assistant",
            content=final_content,
            tool_calls=tool_calls if tool_calls else None,
            metadata=persisted_metadata,
        )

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

        yield (ai_message, ai_text, tool_calls)

    async def materialize_terminal_stream_error(
        self,
        *,
        receipt: dict[str, Any],
        processor: Any,
        step: int,
        total_steps: int,
        iteration: int,
        execution_logs: list[dict],
        current_turn_messages: list[Message],
        session_id_str: str,
        save_execution_log_callback: Any,
        prompt_snapshot: dict[str, Any] | None = None,
        context_token_trace: dict[str, Any] | None = None,
        tool_binding_trace: dict[str, Any] | None = None,
    ):
        """Emit one terminal stream_error and persist the normal assistant tail."""

        response_segment_start_index = len(self.cognitive_segments)

        event = self._materialize_terminal_stream_error_chunk(
            chunk=receipt,
            step=step,
            processor_name=processor.name if processor else None,
        )
        if event:
            yield event
        async for tail_output in self._yield_streaming_tail(
            gathered={"content": [], "tool_calls": [], "metadata": {}},
            current_content_segment=None,
            processor=processor,
            step=step,
            total_steps=total_steps,
            iteration=iteration,
            execution_logs=execution_logs,
            current_turn_messages=current_turn_messages,
            session_id_str=session_id_str,
            save_execution_log_callback=save_execution_log_callback,
            prompt_snapshot=prompt_snapshot,
            context_token_trace=context_token_trace,
            tool_binding_trace=tool_binding_trace,
            response_segment_start_index=response_segment_start_index,
        ):
            yield tail_output

    def _log_messages(self, messages: list[Message]):
        """메시지 로깅 (디버깅용)"""
        logger.debug("[StreamingHandler] Sending %d messages to LLM", len(messages))

        if len(messages) > 10:
            logger.debug("[StreamingHandler] Messages: %d total (showing first 3 and last 2)", len(messages))
            for i in [0, 1, 2]:
                if i < len(messages):
                    self._log_single_message(i, messages[i])
            logger.debug("  ... %d messages omitted ...", len(messages) - 5)
            for i in [len(messages) - 2, len(messages) - 1]:
                if 0 <= i < len(messages):
                    self._log_single_message(i, messages[i])
            return

        for i, msg in enumerate(messages):
            self._log_single_message(i, msg)

    def _log_single_message(self, index: int, msg: Message) -> None:
        if not hasattr(msg, "content"):
            return

        if isinstance(msg.content, list):
            media_count = sum(1 for p in msg.content if isinstance(p, dict) and p.get("type") != "text")
            text_count = sum(1 for p in msg.content if isinstance(p, dict) and p.get("type") == "text")
            logger.debug(
                "  Message %d: role=%s, multimodal=True, text_parts=%d, media_parts=%d",
                index,
                msg.role,
                text_count,
                media_count,
            )
            return

        text_length = len(extract_text(ensure_ucf(msg.content)))
        logger.debug("  Message %d: role=%s, text_only, length=%d", index, msg.role, text_length)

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
        if not (ai_text or ai_message):
            return

        from kait_os_main.core.execution.processor_types.llm.tool_fold import (
            folded_tool_names,
            sanitize_fold_content_for_observability,
            sanitize_fold_tool_call_for_observability,
            sanitize_tool_fold_value_for_observability,
        )

        fold_names = folded_tool_names(processor)
        if ai_message and hasattr(ai_message, "content"):
            raw_content = ensure_ucf(ai_message.content)
        elif ai_text is not None:
            raw_content = ensure_ucf(ai_text)
        else:
            raw_content = ensure_ucf("")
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
            "output_summary": text_summary,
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

        logger.info(
            "[StreamingHandler] Saved AI response to execution_logs: iteration=%s, has_tools=%s, length=%s",
            iteration,
            bool(tool_calls),
            len(text_summary),
        )
        logger.info("[StreamingHandler] Current turn has %d assistant messages so far", len(current_turn_messages))

        await save_execution_log_callback(log_entry, session_id_str)
