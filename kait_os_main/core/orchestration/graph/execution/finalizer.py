"""Pipeline finalization helpers."""

from __future__ import annotations

import copy
import json
import logging
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.cognitive_segment import (
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.content import extract_text, has_visible_content
from kait_os_main.core.common.enums import NodeType, ProcessorType
from kait_os_main.core.common.response_segments import ResponseSegmentsResolver
from kait_os_main.core.common.terminal_finality import (
    POST_TOOL_FINAL_MISSING_DIAGNOSTIC,
    WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY,
    WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY,
    WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY,
    has_non_text_terminal_output,
    is_verified_worker_wait_runtime_yield,
    provider_response_blocked_reason,
    provider_response_successful_terminal,
    resolve_worker_wait_ack_authorization_evidence,
    synthesize_terminal_output_from_segments,
    worker_provider_response_successful_terminal,
)
from kait_os_main.core.runtime.service_ports import (
    collect_unresolved_tool_turn_ids,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.utils.json_utils import clone_json_value

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)
_TOOL_CENTRIC_PROCESSOR_TYPES = {
    ProcessorType.UTCP.value,
}
_GOAL_CONTINUE_SOURCE = "goal_continue"
_GOAL_SILENT_CLOSE_METADATA_KEY = "goal_silent_close"
_GOAL_TERMINAL_ACTIONS = frozenset({"complete", "block", "budget_limited", "clear"})


def _normalize_processor_type_for_classification(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


class ExecutionFinalizer:
    """Builds terminal processor metadata and final SSE payloads."""

    def __init__(self) -> None:
        self._resolver = ResponseSegmentsResolver()

    @staticmethod
    def _canonical_turn_transcript_has_tool_activity(metadata: dict[str, Any] | None) -> bool:
        if not isinstance(metadata, dict):
            return False
        transcript = metadata.get("canonical_turn_transcript")
        if not isinstance(transcript, list):
            return False
        for row in transcript:
            if not isinstance(row, dict):
                continue
            role = str(row.get("role") or "").strip().lower()
            if role == "tool":
                return True
            if role != "assistant":
                continue
            tool_calls = row.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                return True
            content = row.get("content")
            if isinstance(content, list) and any(
                isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
                for part in content
            ):
                return True
        return False

    @staticmethod
    def _canonical_turn_transcript_visible_assistant_output(metadata: dict[str, Any] | None) -> Any | None:
        if not isinstance(metadata, dict):
            return None
        transcript = metadata.get("canonical_turn_transcript")
        if not isinstance(transcript, list):
            return None
        resolved_terminal_tail = resolve_terminal_final_response_from_canonical_turn_transcript(
            canonical_turn_transcript=transcript,
        )
        text = extract_text(resolved_terminal_tail).strip()
        if text:
            return text
        if has_visible_content(resolved_terminal_tail):
            return resolved_terminal_tail
        return None

    @classmethod
    def _metadata_has_tool_activity(cls, metadata: dict[str, Any] | None) -> bool:
        if not isinstance(metadata, dict):
            return False
        for segment in materialize_cognitive_segments_from_metadata(metadata):
            if not isinstance(segment, dict):
                continue
            segment_type = segment.get("type")
            if is_tool_call_segment_type(segment_type) or is_tool_result_segment_type(segment_type):
                return True
        # OpenAI Responses generic function-call metadata can be emitted for
        # argument deltas / output-item progress before KAIT admits a complete,
        # executable tool turn.  That metadata is diagnostic/live-progress
        # evidence, not committed tool activity for terminal-finality.  Keep
        # this predicate aligned with StreamHandler committed_tool_activity:
        # canonical transcript or materialized tool segments are authoritative;
        # generic_function_call_* alone must not force post_tool_final_missing.
        return cls._canonical_turn_transcript_has_tool_activity(metadata)

    @staticmethod
    def _metadata_goal_continue_source(metadata: dict[str, Any] | None) -> bool:
        if not isinstance(metadata, dict):
            return False
        source = str(metadata.get("source") or "").strip().lower()
        return source == _GOAL_CONTINUE_SOURCE and isinstance(metadata.get(_GOAL_CONTINUE_SOURCE), dict)

    @staticmethod
    def _decode_tool_payload(value: Any) -> dict[str, Any] | None:
        if isinstance(value, dict):
            return value
        if not isinstance(value, str):
            value = extract_text(value)
        if not value.strip():
            return None
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        return decoded if isinstance(decoded, dict) else None

    @classmethod
    def _canonical_turn_transcript_has_successful_terminal_goal_action(
        cls,
        metadata: dict[str, Any] | None,
    ) -> bool:
        if not isinstance(metadata, dict):
            return False
        transcript = metadata.get("canonical_turn_transcript")
        if not isinstance(transcript, list):
            return False

        goal_calls: dict[str, str] = {}
        for row in transcript:
            if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "assistant":
                continue
            tool_calls = row.get("tool_calls")
            if isinstance(tool_calls, list):
                for tool_call in tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    function = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
                    name = str(function.get("name") or tool_call.get("name") or "").strip().lower()
                    call_id = str(tool_call.get("id") or "").strip()
                    if name != "goal" or not call_id:
                        continue
                    arguments = cls._decode_tool_payload(function.get("arguments") or tool_call.get("arguments")) or {}
                    action = str(arguments.get("action") or "").strip().lower()
                    if action in _GOAL_TERMINAL_ACTIONS:
                        goal_calls[call_id] = action
            content = row.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() != "tool_use":
                    continue
                name = str(part.get("name") or "").strip().lower()
                call_id = str(part.get("id") or "").strip()
                if name != "goal" or not call_id:
                    continue
                arguments = cls._decode_tool_payload(part.get("input")) or {}
                action = str(arguments.get("action") or "").strip().lower()
                if action in _GOAL_TERMINAL_ACTIONS:
                    goal_calls[call_id] = action

        if not goal_calls:
            return False
        for row in transcript:
            if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "tool":
                continue
            call_id = str(row.get("tool_call_id") or row.get("id") or "").strip()
            action = goal_calls.get(call_id)
            if not action:
                continue
            payload = cls._decode_tool_payload(row.get("content"))
            if not isinstance(payload, dict):
                continue
            success = payload.get("success") is True or payload.get("ok") is True
            result_action = str(payload.get("goal_action") or payload.get("action") or "").strip().lower()
            if success and result_action == action and result_action in _GOAL_TERMINAL_ACTIONS:
                return True
        return False

    @classmethod
    def _metadata_allows_goal_silent_close(cls, metadata: dict[str, Any] | None) -> bool:
        return (
            cls._metadata_goal_continue_source(metadata)
            and provider_response_successful_terminal(metadata.get("response_status") if isinstance(metadata, dict) else None)
            and cls._canonical_turn_transcript_has_successful_terminal_goal_action(metadata)
        )


    @classmethod
    def _metadata_allows_worker_wait_silent_close(
        cls,
        metadata: dict[str, Any] | None,
        *,
        processor_type: Any,
    ) -> bool:
        if _normalize_processor_type_for_classification(processor_type) != ProcessorType.LLM.value:
            return False
        if not isinstance(metadata, dict) or not is_verified_worker_wait_runtime_yield(metadata):
            return False
        if not worker_provider_response_successful_terminal(metadata.get("response_status")):
            return False
        transcript = metadata.get("canonical_turn_transcript")
        return (
            isinstance(transcript, list)
            and cls._canonical_turn_transcript_has_tool_activity(metadata)
            and not collect_unresolved_tool_turn_ids(transcript)
            and resolve_worker_wait_ack_authorization_evidence(
                canonical_turn_transcript=transcript,
                trusted_ack_evidence=metadata.get(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY),
            )
            is not None
        )


    @classmethod
    def metadata_allows_worker_wait_silent_close(
        cls,
        metadata: dict[str, Any] | None,
        *,
        processor_type: Any,
    ) -> bool:
        """Return whether an authoritative LLM processor may close an empty worker wait."""
        return cls._metadata_allows_worker_wait_silent_close(
            metadata,
            processor_type=processor_type,
        )

    @staticmethod
    def _attach_goal_silent_close_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        next_metadata = clone_json_value(metadata)
        next_metadata[_GOAL_SILENT_CLOSE_METADATA_KEY] = {
            "intentional": True,
            "reason": "goal_continue_terminal_action_without_new_user_value",
        }
        return next_metadata

    @classmethod
    def _metadata_requires_post_tool_final(
        cls,
        metadata: dict[str, Any] | None,
        *,
        output: Any = None,
        processor_type: Any = None,
    ) -> bool:
        if not isinstance(metadata, dict):
            return False
        # Provider lifecycle status is not a post-tool-finality owner.  A
        # non-terminal provider response must remain diagnosable as provider
        # terminal-state evidence instead of being rewritten as KAIT's
        # post_tool_final_missing contract.
        if has_non_text_terminal_output(output):
            return False
        if synthesize_terminal_output_from_segments(metadata, after_tool_activity_only=True) is not None:
            return False
        transcript = metadata.get("canonical_turn_transcript")
        if isinstance(transcript, list) and cls._canonical_turn_transcript_has_tool_activity(metadata):
            resolved_terminal_tail = resolve_terminal_final_response_from_canonical_turn_transcript(
                canonical_turn_transcript=transcript,
                fallback_content=output,
            )
            if has_visible_content(resolved_terminal_tail):
                return False
            return not (
                cls._metadata_allows_goal_silent_close(metadata)
                or cls._metadata_allows_worker_wait_silent_close(
                    metadata,
                    processor_type=processor_type,
                )
            )
        # Generic function-call metadata alone is diagnostic/live-progress
        # evidence.  Without canonical transcript tool activity or materialized
        # tool segments above, there is no authoritative unresolved tool turn
        # that requires a post-tool assistant tail at Graph finalization time.
        return False

    @staticmethod
    def _attach_post_tool_missing_stream_error(
        metadata: dict[str, Any],
        *,
        output: Any,
        processor_name: Any,
        step: Any,
    ) -> dict[str, Any]:
        next_metadata = clone_json_value(metadata)
        provider_blocked_reason = provider_response_blocked_reason(next_metadata.get("response_status"))
        reason = provider_blocked_reason or POST_TOOL_FINAL_MISSING_DIAGNOSTIC
        diagnostic = (
            "provider_response_not_terminal_at_finalization"
            if provider_blocked_reason
            else POST_TOOL_FINAL_MISSING_DIAGNOSTIC
        )
        error_message = (
            "Provider response did not reach a terminal success status before KAIT finalization."
            if provider_blocked_reason
            else "Tool activity was observed but no final assistant content was produced after tool execution."
        )
        next_metadata.setdefault(
            "stream_error",
            {
                "error": error_message,
                "reason": reason,
                "partial_output_preserved": bool(extract_text(output).strip()),
                "processor_name": processor_name,
                "step": step,
                "response_status": next_metadata.get("response_status"),
                "openai_response_id": next_metadata.get("openai_response_id"),
                "diagnostic": diagnostic,
            },
        )
        return next_metadata

    @staticmethod
    def _is_input_passthrough_processor(proc_info: dict[str, Any]) -> bool:
        metadata = proc_info.get("metadata") if isinstance(proc_info.get("metadata"), dict) else {}
        node_type = str(metadata.get("node_type") or "").strip().lower()
        processor_type = _normalize_processor_type_for_classification(
            proc_info.get("type") or metadata.get("processor_type")
        )
        return node_type in {NodeType.INPUT.value, "input_node", "input"} or processor_type in {
            NodeType.INPUT.value,
            "input_node",
            "input",
        }

    def build_terminal_processors(self, ctx: ExecutionContext) -> list[dict[str, Any]]:
        terminal_processors: list[dict[str, Any]] = []
        resolver = self._resolver

        # 마지막으로 실행된 프로세서 찾기 (터미널 노드 판별용)
        last_exec_idx = len(ctx.executed_processors) - 1

        for idx, proc_info in enumerate(ctx.executed_processors):
            proc_config = proc_info.get("config") or {}
            response_segments = resolver.resolve(proc_config)
            should_persist = resolver.should_persist_to_db(response_segments, proc_config)

            # ✅ FIX: 그래프의 마지막 노드라면 ScriptNode라도 강제로 저장 (결과 반환 보장)
            is_last_node = idx == last_exec_idx
            processor_type = proc_info.get("type") or proc_info.get("metadata", {}).get("processor_type")

            normalized_processor_type = _normalize_processor_type_for_classification(processor_type)
            is_script_node = (
                proc_info.get("metadata", {}).get("node_type") == NodeType.SCRIPT.value
                or normalized_processor_type == "script_node"
            )

            if is_last_node and is_script_node:
                should_persist = True
                logger.info("[Finalizer] Forcing persistence for terminal ScriptNode")

            # 디버그: response_segments 확인
            logger.info(
                "[Finalizer] proc=%s | config.response_segments=%s | resolved=%s | should_persist=%s",
                proc_info.get("processor_name"),
                proc_config.get("response_segments"),
                response_segments,
                should_persist,
            )

            if self._is_input_passthrough_processor(proc_info):
                logger.info(
                    "[Finalizer] Skipping InputNode passthrough output from assistant terminal persistence: %s (step %s)",
                    proc_info.get("processor_name"),
                    proc_info.get("step"),
                )
                continue

            if not should_persist:
                logger.info(
                    "[GraphExecutor] 🔄 IPC-only processor: %s (step %s) - will NOT be saved to DB",
                    proc_info.get("processor_name"),
                    proc_info.get("step"),
                )
                continue

            output = proc_info.get("output")
            raw_metadata = proc_info.get("metadata", {})
            metadata = clone_json_value(raw_metadata) if isinstance(raw_metadata, dict) else {}

            metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
            authoritative_processor_type = _normalize_processor_type_for_classification(
                proc_info.get("type")
            )
            worker_wait_receipt_authorized = self._metadata_allows_worker_wait_silent_close(
                metadata,
                processor_type=authoritative_processor_type,
            )
            if WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY in metadata and not worker_wait_receipt_authorized:
                metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
                metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
                logger.warning(
                    "[Finalizer] Removed worker-wait runtime receipt from non-authoritative processor: processor=%s step=%s type=%s",
                    proc_info.get("processor_name"),
                    proc_info.get("step"),
                    authoritative_processor_type or "missing",
                )

            # Segment or canonical_turn_transcript-owned tool activity is persistable runtime truth.
            has_tool_activity = self._metadata_has_tool_activity(metadata)
            requires_post_tool_final = self._metadata_requires_post_tool_final(
                metadata,
                output=output,
                processor_type=authoritative_processor_type,
            )
            goal_silent_close = (
                not requires_post_tool_final
                and not has_visible_content(output)
                and self._metadata_allows_goal_silent_close(metadata)
            )

            worker_wait_silent_close = (
                not requires_post_tool_final
                and not has_visible_content(output)
                and worker_wait_receipt_authorized
            )
            if goal_silent_close:
                metadata = self._attach_goal_silent_close_metadata(metadata)

            if (goal_silent_close or worker_wait_silent_close) and not has_visible_content(output):
                # ResponseProcessor may encode an empty assistant result as a
                # non-empty UCF list containing only an empty text part. Silent
                # terminal contracts normalize that representation to explicit
                # empty output before truthiness-based Graph branches run.
                output = ""

            if not output and not has_tool_activity and not requires_post_tool_final:
                logger.info(
                    "[Finalizer] Skipping processor %s - no output and no tool activity",
                    proc_info.get("processor_name"),
                )
                continue

            if output and requires_post_tool_final:
                interrupted_metadata = self._attach_post_tool_missing_stream_error(
                    metadata,
                    output=output,
                    processor_name=proc_info.get("processor_name"),
                    step=proc_info.get("step"),
                )
                terminal_processors.append(
                    {
                        "processor_name": proc_info.get("processor_name"),
                        "processor_id": proc_info.get("processor_id"),
                        "step": proc_info.get("step"),
                        "output": "",
                        "metadata": interrupted_metadata,
                        "config": clone_json_value(proc_config),
                    }
                )
                logger.warning(
                    "[GraphExecutor] terminal_tool_activity_without_resolved_post_tool_final: processor=%s step=%s output_len=%s",
                    proc_info.get("processor_name"),
                    proc_info.get("step"),
                    len(extract_text(output).strip()),
                )
                continue

            # ✅ output이 비어있지만 도구 활동이 있으면 "응답 중단됨" 표시
            # 하지만 도구 노드(그래프 인라인)나 도구 성격의 프로세서(UTCP, API)는 정상적으로 응답이 없을 수 있음
            if not output and has_tool_activity:
                transcript_output = self._canonical_turn_transcript_visible_assistant_output(metadata)
                if transcript_output is not None:
                    final_output = transcript_output
                    terminal_processors.append(
                        {
                            "processor_name": proc_info.get("processor_name"),
                            "processor_id": proc_info.get("processor_id"),
                            "step": proc_info.get("step"),
                            "output": final_output,
                            "metadata": clone_json_value(metadata),
                            "config": clone_json_value(proc_config),
                        }
                    )
                    logger.info(
                        "[GraphExecutor] ✅ Terminal processor: %s (step %s) - restored visible output from canonical_turn_transcript",
                        proc_info.get("processor_name"),
                        proc_info.get("step"),
                    )
                    continue

                # Renderable media generation segments are terminal output even when no text is produced.
                synthesized_output = None if requires_post_tool_final else synthesize_terminal_output_from_segments(metadata)
                if synthesized_output is not None:
                    final_output = synthesized_output
                    terminal_processors.append(
                        {
                            "processor_name": proc_info.get("processor_name"),
                            "processor_id": proc_info.get("processor_id"),
                            "step": proc_info.get("step"),
                            "output": final_output,
                            "metadata": clone_json_value(metadata),
                            "config": clone_json_value(proc_config),
                        }
                    )
                    logger.info(
                        "[GraphExecutor] ✅ Terminal processor: %s (step %s) - synthesized multimodal output from cognitiveSegments",
                        proc_info.get("processor_name"),
                        proc_info.get("step"),
                    )
                    continue

                node_type = metadata.get("node_type")
                processor_type = proc_info.get("type") or metadata.get("processor_type")
                normalized_processor_type = _normalize_processor_type_for_classification(processor_type)

                # 도구 성격의 노드들은 응답 텍스트가 명시적으로 없을 수 있음
                is_tool_centric = (
                    node_type in {NodeType.TOOL.value, NodeType.API.value, "tool_node", "api_node"}
                    or normalized_processor_type in _TOOL_CENTRIC_PROCESSOR_TYPES
                )

                if goal_silent_close:
                    final_output = ""
                    logger.info(
                        "[GraphExecutor] Goal continuation terminal action closed silently: processor=%s step=%s",
                        proc_info.get("processor_name"),
                        proc_info.get("step"),
                    )
                elif worker_wait_silent_close:
                    final_output = ""
                    logger.info(
                        "[GraphExecutor] Wake-backed worker wait closed current terminal projection silently: processor=%s step=%s",
                        proc_info.get("processor_name"),
                        proc_info.get("step"),
                    )
                elif is_tool_centric:
                    final_output = ""
                elif requires_post_tool_final:
                    metadata = self._attach_post_tool_missing_stream_error(
                        metadata,
                        output=output,
                        processor_name=proc_info.get("processor_name"),
                        step=proc_info.get("step"),
                    )
                    final_output = ""
                    logger.warning(
                        "[GraphExecutor] terminal_tool_activity_without_resolved_post_tool_final: processor=%s step=%s output_len=0",
                        proc_info.get("processor_name"),
                        proc_info.get("step"),
                    )
                else:
                    # AI 모델(LLM)인 경우 output이 없는데 도구 활동만 있다면 중단된 것으로 간주
                    final_output = "[응답이 중단되었습니다]"
            else:
                final_output = output if output is not None else ""

            terminal_processors.append(
                {
                    "processor_name": proc_info.get("processor_name"),
                    "processor_id": proc_info.get("processor_id"),
                    "step": proc_info.get("step"),
                    "output": final_output,
                    "metadata": clone_json_value(metadata),
                    "config": clone_json_value(proc_config),
                }
            )
            logger.info(
                "[GraphExecutor] ✅ Terminal processor: %s (step %s) - will be saved to DB (has_output=%s, has_tool_activity=%s)",
                proc_info.get("processor_name"),
                proc_info.get("step"),
                bool(output),
                has_tool_activity,
            )

        return self._deduplicate_terminal_processors(terminal_processors)

    @staticmethod
    def _terminal_identity_key(terminal_proc: dict[str, Any]) -> tuple[str, str, Any] | None:
        """Retry 등으로 누적된 동일 terminal 후보를 식별하기 위한 키."""
        metadata = terminal_proc.get("metadata")
        node_id = metadata.get("node_id") if isinstance(metadata, dict) else None
        step = terminal_proc.get("step")
        if node_id not in (None, ""):
            return ("node", str(node_id), step)

        processor_id = terminal_proc.get("processor_id")
        if processor_id not in (None, ""):
            return ("processor", str(processor_id), step)

        return None

    def _deduplicate_terminal_processors(self, terminal_processors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """동일 terminal(identity) 중 최신 항목만 유지한다."""
        if len(terminal_processors) <= 1:
            return terminal_processors

        selected_reversed: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, Any]] = set()
        dropped = 0

        for terminal_proc in reversed(terminal_processors):
            key = self._terminal_identity_key(terminal_proc)
            if key is None:
                selected_reversed.append(terminal_proc)
                continue
            if key in seen_keys:
                dropped += 1
                continue
            seen_keys.add(key)
            selected_reversed.append(terminal_proc)

        deduped = list(reversed(selected_reversed))
        if dropped > 0:
            logger.info(
                "[Finalizer] Deduplicated terminal processors: %s -> %s (dropped=%s)",
                len(terminal_processors),
                len(deduped),
                dropped,
            )
        return deduped

    @staticmethod
    def extract_cognitive_segments(terminal_processors: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        """terminal_processors에서 최신 cognitiveSegments를 추출한다."""
        if not terminal_processors:
            return None
        for proc in reversed(terminal_processors):
            metadata = proc.get("metadata") or {}
            if isinstance(metadata, dict):
                segments = materialize_cognitive_segments_from_metadata(metadata)
                if segments:
                    return clone_json_value(segments)
        return None
