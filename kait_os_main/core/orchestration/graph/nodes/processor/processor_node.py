"""ProcessorUnit node executor."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import extract_text, is_media_part
from kait_os_main.core.common.enums import NodeType, SegmentType
from kait_os_main.core.common.events import extract_event_payload
from kait_os_main.core.common.interrupts import InterruptInfo, apply_interrupt_defaults
from kait_os_main.core.common.response_segments import ResponseSegmentsResolver
from kait_os_main.core.common.terminal_finality import is_verified_worker_wait_runtime_yield
from kait_os_main.core.common.token_usage import extract_usage_from_metadata
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.config import Config
from kait_os_main.core.runtime.service_ports import (
    build_finalized_owner_input_boundary,
    get_owner_input_attestation_pipeline_key,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_truncation import truncate_text_middle

from ...events import ExecutionEvent
from ...events import event as evt
from ...execution.context_keys import (
    EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY,
    SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY,
    MESSENGER_DELIVERY_PIPELINE_KEY,
    PIPELINE_EDGE_INFO,
    PIPELINE_EXECUTION_CONTEXT,
    PIPELINE_RUN_CACHE,
    PIPELINE_SELECTIVE_OPTIONS,
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
    merge_filter_params_preserving_runtime_authority,
)
from ...execution.execution_config_overrides import resolve_execution_node_config
from ...internal_events import (
    InternalEventType,
    build_failed_attempt_state,
    build_interrupt_request,
    build_output_update,
)
from ...node_types import resolve_node_type
from ..base import NodeExecutor

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class ProcessorStreamState:
    """Processor 실행 스트림 상태."""

    final_output: Any = ""
    processor_text_output: str = ""
    tool_logs: list[dict[str, Any]] = field(default_factory=list)
    result_metadata: dict[str, Any] | None = None
    interrupted: bool = False


class ProcessorNodeExecutor(NodeExecutor):
    """Executes nodes backed by a ProcessorUnit."""

    HANDLED_TYPES = {NodeType.PROCESSOR}

    @staticmethod
    def _contains_non_text_content(value: Any) -> bool:
        """실제 멀티모달 출력(media part 포함) 여부를 검사한다."""
        if isinstance(value, list):
            for part in value:
                if is_media_part(part):
                    return True
            return False
        if isinstance(value, dict):
            content = value.get("content")
            if content is not None:
                return ProcessorNodeExecutor._contains_non_text_content(content)
        return False

    @classmethod
    def _has_renderable_output(cls, value: Any) -> bool:
        if cls._contains_non_text_content(value):
            return True
        return bool(extract_text(value).strip())

    @staticmethod
    def _build_input_preview(current_input: Any) -> str:
        if isinstance(current_input, str):
            max_chars = int(Config.PIPELINE_DEBUG_PREVIEW_LENGTH)
            if len(current_input) <= max_chars:
                return current_input
            return " ".join(truncate_text_middle(current_input, max_chars=max_chars).split())
        if isinstance(current_input, list):
            preview_parts = []
            for part in current_input:
                if isinstance(part, dict):
                    if part.get("type") == "inline_data":
                        preview_parts.append(
                            f"{{'type': 'inline_data', 'mime_type': '{part.get('mime_type')}', 'filename': '{part.get('filename')}'}}"
                        )
                    else:
                        preview_parts.append(str(part)[:100])
                else:
                    preview_parts.append(str(part)[:100])
            return str(preview_parts)
        return str(current_input)[:200]

    @staticmethod
    def _get_event_data(event: Any) -> dict[str, Any] | None:
        if isinstance(event, ExecutionEvent):
            return event.to_dict()
        if isinstance(event, dict):
            return event
        if isinstance(event, str):
            try:
                return json.loads(event)
            except Exception as parse_error:  # pragma: no cover - defensive
                logger.debug("Failed to parse event data: %s", parse_error)
                return None
        return None

    @staticmethod
    def _extract_token_content(data_payload: dict[str, Any]) -> str:
        token_content = data_payload.get("content", "")
        if not token_content and "delta" in data_payload:
            delta = data_payload["delta"]
            if isinstance(delta, dict) and delta.get("type") == "text":
                token_content = delta.get("text", "")
        if isinstance(token_content, str):
            return token_content
        return extract_text(token_content)

    @staticmethod
    def _merge_runtime_canonical_turn_transcript(
        metadata: dict[str, Any] | None,
        canonical_turn_transcript: Any,
    ) -> dict[str, Any] | None:
        if not isinstance(canonical_turn_transcript, list) or not canonical_turn_transcript:
            return metadata

        merged = clone_json_value(metadata) if isinstance(metadata, dict) else {}
        merged["canonical_turn_transcript"] = clone_json_value(canonical_turn_transcript)
        return merged

    @staticmethod
    def _extract_result_output(output_data: Any) -> Any:
        if isinstance(output_data, dict):
            if "content" not in output_data and "text" not in output_data:
                return output_data
            content_value = output_data.get("content")
            text_value = output_data.get("text", "")
            if content_value not in (None, "", []):
                return content_value
            return text_value
        return output_data if output_data is not None else ""

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """ProcessorUnit 참조 노드를 처리

        처리 조건:
        - type="processor" (processor_id + processor_type 필수)
        """
        return resolve_node_type(node_data) == NodeType.PROCESSOR

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        logger.debug("[ProcessorNode] Execute called: node_id=%s, step=%s/%s", node_id, step, ctx.total_steps)
        (
            processor,
            context_builder,
            processor_runner,
            execution_log_service,
            selective_edge_info,
            selective_options,
        ) = self._resolve_dependencies(node_id=node_id, kwargs=kwargs)
        processor_metadata = await self._prepare_processor_metadata(
            processor=processor,
            node_data=node_data,
            ctx=ctx,
        )

        stream_state = ProcessorStreamState()
        try:
            self._log_input_preview(ctx)
            pipeline_state = self._build_pipeline_state(
                ctx=ctx,
                node_id=node_id,
                processor=processor,
                context_builder=context_builder,
                selective_edge_info=selective_edge_info,
                selective_options=selective_options,
            )
            processor_start_time = time.perf_counter()
            async for emitted_event in self._stream_processor_events(
                processor=processor,
                processor_runner=processor_runner,
                node_id=node_id,
                node_data=node_data,
                ctx=ctx,
                pipeline_state=pipeline_state,
                stream_state=stream_state,
            ):
                yield emitted_event
            if stream_state.interrupted:
                return

            self._apply_execution_result(
                node_id=node_id,
                processor=processor,
                processor_metadata=processor_metadata,
                ctx=ctx,
                stream_state=stream_state,
            )

            processor_log = self._build_processor_log(
                processor=processor,
                ctx=ctx,
                final_output=stream_state.final_output,
            )
            await ctx.add_log(processor_log)
            ctx.record_timestamp("assistant" if ctx.current_step == ctx.total_steps else "processor")
            await execution_log_service.add_log(ctx.session_id, processor_log)

            processor_execution_time_ms = (time.perf_counter() - processor_start_time) * 1000
            input_tokens, output_tokens, total_tokens, thinking_time_ms = self._extract_usage_metrics(
                stream_state.result_metadata
            )

            async for completion_event in self._emit_completion_events(
                node_id=node_id,
                processor=processor,
                ctx=ctx,
                final_output=stream_state.final_output,
                processor_text_output=stream_state.processor_text_output,
                processor_execution_time_ms=processor_execution_time_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                thinking_time_ms=thinking_time_ms,
            ):
                yield completion_event

            yield build_output_update(stream_state.final_output, metadata=stream_state.result_metadata)
        except asyncio.CancelledError:
            logger.info("[ProcessorNode] Execution cancelled for node %s", node_id)
            raise
        except Exception as exc:
            async for error_event in self._handle_execution_exception(
                node_id=node_id,
                processor=processor,
                processor_metadata=processor_metadata,
                ctx=ctx,
                exc=exc,
                stream_state=stream_state,
            ):
                yield error_event
            raise

    def _resolve_dependencies(
        self,
        *,
        node_id: str,
        kwargs: dict[str, Any],
    ) -> tuple[Any, Any, Any, Any, list[dict[str, Any]], list[dict[str, Any]]]:
        processor = kwargs.get("processor")
        context_builder = kwargs.get("context_builder")
        processor_runner = kwargs.get("processor_runner")
        execution_log_service = kwargs.get("execution_log_service")
        selective_edge_info: list[dict[str, Any]] = kwargs.get("selective_edge_info") or []
        selective_options: list[dict[str, Any]] = kwargs.get("selective_options") or []

        # Always prefer the current singleton builder at processor-node boundaries.
        # This enables safe hot-reload adoption on the next recursion/node turn
        # without mutating an in-flight builder instance.
        try:
            from kait_os_main.core.context.provider import get_context_builder_instance

            live_context_builder = get_context_builder_instance()
            if live_context_builder is not None:
                context_builder = live_context_builder
        except Exception as exc:
            logger.debug("[ProcessorNode] Failed to resolve live ContextBuilder: %s", exc)

        if not processor:
            raise ValueError(f"Processor data missing for node '{node_id}'")
        if context_builder is None or processor_runner is None or execution_log_service is None:
            raise ValueError("Processor node execution requires context and runner services")

        return (
            processor,
            context_builder,
            processor_runner,
            execution_log_service,
            selective_edge_info,
            selective_options,
        )

    async def _prepare_processor_metadata(
        self,
        *,
        processor: Any,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
    ) -> dict[str, Any]:
        processor_metadata = ctx.create_processor_metadata(processor, ctx.current_step)
        processor_metadata["input"] = ctx.current_input
        processor_metadata["input_type"] = ctx.input_type
        processor_metadata["config"] = self.build_config_for_finalizer(node_data, processor)
        return processor_metadata

    @staticmethod
    def _ensure_executed_processor_entry(
        *,
        ctx: "ExecutionContext",
        processor_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        existing = None
        if ctx.executed_processors and ctx.executed_processors[-1].get("step") == ctx.current_step:
            candidate = ctx.executed_processors[-1]
            if not isinstance(processor_metadata, dict):
                existing = candidate
            else:
                candidate_identity = candidate.get("processor_id") or candidate.get("processor_name") or candidate.get("name")
                metadata_identity = processor_metadata.get("processor_id") or processor_metadata.get(
                    "processor_name"
                ) or processor_metadata.get("name")
                if not candidate_identity or (
                    metadata_identity and str(candidate_identity).strip() == str(metadata_identity).strip()
                ):
                    existing = candidate

        if existing is None:
            executed_processor = clone_json_value(processor_metadata) if isinstance(processor_metadata, dict) else {}
            ctx.executed_processors.append(executed_processor)
        else:
            executed_processor = existing
            for key, value in (processor_metadata or {}).items():
                if key not in {"metadata", "output"} and value is not None and executed_processor.get(key) in (None, "", {}):
                    executed_processor[key] = clone_json_value(value)
        if not isinstance(executed_processor.get("metadata"), dict):
            executed_processor["metadata"] = {}
        executed_processor.setdefault("step", ctx.current_step)
        executed_processor.setdefault("output", None)
        return executed_processor

    def _log_input_preview(self, ctx: "ExecutionContext") -> None:
        logger.info(
            "[GraphExecutor] Step %s: input preview='%s'",
            ctx.current_step,
            self._build_input_preview(ctx.current_input),
        )

    @staticmethod
    def _sync_skill_snapshot_to_tool_execution_context(pipeline_state: dict[str, Any]) -> None:
        updates: dict[str, Any] = {}
        if "skill_manifest_snapshot" in pipeline_state:
            updates["skill_manifest_snapshot"] = clone_json_value(pipeline_state.get("skill_manifest_snapshot"))
            updates["skill_manifest_conflicts"] = clone_json_value(pipeline_state.get("skill_manifest_conflicts", []))
        elif "skill_manifest_conflicts" in pipeline_state:
            updates["skill_manifest_conflicts"] = clone_json_value(pipeline_state.get("skill_manifest_conflicts"))
        if "skill_manifest_snapshot_fingerprint" in pipeline_state:
            updates["skill_manifest_snapshot_fingerprint"] = clone_json_value(
                pipeline_state.get("skill_manifest_snapshot_fingerprint")
            )
        if not updates:
            return

        from kait_os_main.tools.tool_context import update_tool_execution_context

        update_tool_execution_context(updates)
        logger.debug(
            "[GraphExecutor] Synced Skill snapshot into tool execution context: manifests=%s conflicts=%s",
            len(updates.get("skill_manifest_snapshot") or {}),
            len(updates.get("skill_manifest_conflicts") or []),
        )

    def _build_pipeline_state(
        self,
        *,
        ctx: "ExecutionContext",
        node_id: str,
        processor: Any,
        context_builder: Any,
        selective_edge_info: list[dict[str, Any]],
        selective_options: list[dict[str, Any]],
    ) -> dict[str, Any]:
        pipeline_state = context_builder.update_context_incrementally(
            base_context=ctx.base_context,
            current_input=ctx.current_input,
            original_user_input=ctx.initial_input,
            previous_output=ctx.get_last_output(),
            execution_logs=ctx.accumulated_logs,
            current_step=ctx.current_step,
            total_steps=ctx.total_steps,
        )
        pipeline_state[PIPELINE_EXECUTION_CONTEXT] = ctx
        pipeline_state["current_processor"] = processor
        pipeline_state["pipeline_graph"] = ctx.pipeline_graph
        pipeline_state["processor_map"] = ctx.processor_map
        pipeline_state[PIPELINE_RUN_CACHE] = ctx.cache_dict()
        pipeline_state["node_id"] = node_id
        execution_id = str(getattr(ctx, "execution_id", "") or "").strip()
        if execution_id:
            pipeline_state["execution_id"] = execution_id
        turn_id = str(getattr(ctx, "turn_id", "") or "").strip()
        if turn_id:
            pipeline_state["turn_id"] = turn_id

        if ctx.parallel_group_id:
            pipeline_state["parallel_group_id"] = ctx.parallel_group_id
        if selective_edge_info is not None:
            pipeline_state[PIPELINE_EDGE_INFO] = selective_edge_info
        if selective_options is not None:
            pipeline_state[PIPELINE_SELECTIVE_OPTIONS] = selective_options

        ctx._last_pipeline_state = pipeline_state

        if getattr(ctx, "processor_names", None):
            pipeline_state["processor_list"] = ctx.processor_names
        if ctx.attachments:
            pipeline_state["attachments"] = ctx.attachments

        if ctx.world_session_id:
            pipeline_state["world_session_id"] = ctx.world_session_id
            logger.info(
                "[GraphExecutor] Added world_session_id to pipeline_state: %s",
                ctx.world_session_id,
            )
        else:
            logger.debug(
                "[GraphExecutor] No world_session_id in context (value: %s)",
                ctx.world_session_id,
            )

        request_input_data = getattr(ctx, "request_input_data", None)
        if isinstance(request_input_data, dict):
            server_owned_pipeline_state = request_input_data.get(
                REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY
            )
            if isinstance(server_owned_pipeline_state, dict):
                messenger_delivery = server_owned_pipeline_state.get(
                    MESSENGER_DELIVERY_PIPELINE_KEY
                )
                if isinstance(messenger_delivery, dict):
                    pipeline_state[MESSENGER_DELIVERY_PIPELINE_KEY] = clone_json_value(
                        messenger_delivery
                    )
                owner_input_key = get_owner_input_attestation_pipeline_key()
                owner_input_boundary = server_owned_pipeline_state.get(
                    owner_input_key
                )
                if isinstance(owner_input_boundary, dict):
                    pipeline_state[owner_input_key] = (
                        build_finalized_owner_input_boundary(owner_input_boundary)
                    )
                # Subagent worker contract: server-owned, restored verbatim. A
                # malformed contract fails the node rather than running the
                # worker with the parent's full authority.
                from kait_os_main.core.agents.worker_contract import (
                    SUBAGENT_WORKER_PIPELINE_KEY,
                    SubagentWorkerContract,
                    project_worker_contract_into_pipeline_state,
                )

                worker_payload = server_owned_pipeline_state.get(SUBAGENT_WORKER_PIPELINE_KEY)
                if worker_payload is not None:
                    worker_contract = SubagentWorkerContract.model_validate(worker_payload)
                    project_worker_contract_into_pipeline_state(pipeline_state, worker_contract)
                # Per-execution processor config overrides (trigger-selected preset):
                # server-owned, applied to this execution's node_config only.
                execution_overrides = server_owned_pipeline_state.get(
                    EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY
                )
                if isinstance(execution_overrides, dict) and execution_overrides:
                    pipeline_state[EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY] = clone_json_value(
                        execution_overrides
                    )
                # Per-session execution override (model connection id, reasoning
                # effort): server-owned, applied to this invocation only.
                session_execution_override = server_owned_pipeline_state.get(
                    SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY
                )
                if isinstance(session_execution_override, dict) and session_execution_override:
                    pipeline_state[SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY] = clone_json_value(
                        session_execution_override
                    )

        if ctx.filter_params:
            dropped_keys = merge_filter_params_preserving_runtime_authority(
                pipeline_state,
                ctx.filter_params,
            )
            admitted_filter_keys = [key for key in ctx.filter_params if str(key) not in dropped_keys]
            logger.info(
                "[GraphExecutor] Added filter_params to pipeline_state: %s",
                admitted_filter_keys,
            )
            if dropped_keys:
                logger.warning(
                    "[GraphExecutor] Ignored filter_params that conflict with runtime-owned pipeline state: %s",
                    dropped_keys,
                )

        if isinstance(request_input_data, dict):
            pipeline_state.setdefault("execution_input_data", request_input_data)
            pipeline_state.setdefault("input_data", request_input_data)

            current_turn_user_message_id = request_input_data.get("current_turn_user_message_id")
            if current_turn_user_message_id not in (None, ""):
                pipeline_state["current_turn_user_message_id"] = str(current_turn_user_message_id)
            request_metadata = request_input_data.get("metadata")
            if isinstance(request_metadata, dict):
                pipeline_state["request_metadata"] = request_metadata

        self._sync_skill_snapshot_to_tool_execution_context(pipeline_state)
        return pipeline_state

    async def _stream_processor_events(
        self,
        *,
        processor: Any,
        processor_runner: Any,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        pipeline_state: dict[str, Any],
        stream_state: ProcessorStreamState,
    ) -> AsyncGenerator[ExecutionEvent | dict[str, Any], None]:
        normalized_session_id = coerce_uuid(ctx.session_id)
        resolved_node_config = resolve_execution_node_config(
            node_data=node_data,
            processor=processor,
            overrides=pipeline_state.get(EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY),
        )
        if resolved_node_config is not node_data and isinstance(node_data.get("config_overrides"), dict):
            logger.warning(
                "[ProcessorNode] Execution config override supersedes node-level config_overrides: "
                "node=%s processor=%s",
                node_id,
                getattr(processor, "processor_id", None),
            )
        async for event in processor_runner.stream_processor_and_get_logs(
            processor=processor,
            input_text=ctx.current_input,
            session_id=normalized_session_id,
            ai_instance_id=ctx.ai_instance_id,
            pipeline_state=pipeline_state,
            step=ctx.current_step,
            total_steps=ctx.total_steps,
            node_config=resolved_node_config,
        ):
            event_data = self._get_event_data(event)
            skip_event, interrupt_event = self._consume_internal_event(
                node_id=node_id,
                event_data=event_data,
                ctx=ctx,
                stream_state=stream_state,
            )
            if interrupt_event is not None:
                stream_state.interrupted = True
                yield interrupt_event
                return
            if skip_event:
                continue
            yield self._to_execution_event(event=event, event_data=event_data)

    def _consume_internal_event(
        self,
        *,
        node_id: str,
        event_data: dict[str, Any] | None,
        ctx: "ExecutionContext",
        stream_state: ProcessorStreamState,
    ) -> tuple[bool, dict[str, Any] | None]:
        if not isinstance(event_data, dict):
            return False, None

        event_type = event_data.get("event")
        if event_type == InternalEventType.RESULT.value:
            data_payload = event_data.get("data", {})
            output_data = data_payload.get("output")
            stream_state.final_output = self._extract_result_output(output_data)
            stream_state.result_metadata = self._merge_runtime_canonical_turn_transcript(
                data_payload.get("metadata"),
                data_payload.get("canonical_turn_transcript"),
            )
            return True, None

        if event_type == InternalEventType.SELECT_ROUTE.value:
            selection = event_data.get("data", {})
            node_ref = selection.get("node_id")
            if node_ref:
                ctx._selected_route_command = {"node_id": node_ref}
                logger.info(
                    "[GraphExecutor] Stored routing command: node_id='%s'",
                    node_ref,
                )
            return True, None

        if event_type == InternalEventType.INTERRUPT.value:
            interrupt_info: InterruptInfo = event_data.get("data", {})
            apply_interrupt_defaults(
                interrupt_info,
                continue_node_id=node_id,
                source_node_id=node_id,
            )
            return True, build_interrupt_request(interrupt_info)

        if event_type == "llm_token":
            data_payload = event_data.get("data", {})
            stream_state.processor_text_output += self._extract_token_content(data_payload)

        return False, None

    @staticmethod
    def _to_execution_event(
        *,
        event: Any,
        event_data: dict[str, Any] | None,
    ) -> ExecutionEvent:
        if isinstance(event, ExecutionEvent):
            return event

        if isinstance(event_data, dict):
            payload = extract_event_payload(event_data)
            return ExecutionEvent(
                event_type=event_data.get("event", "info"),
                data=payload,
                step=payload.get("step"),
                node_id=payload.get("node_id"),
                processor_name=payload.get("processor_name"),
            )

        if isinstance(event, str):
            return ExecutionEvent.from_sse_string(event)

        return ExecutionEvent(
            event_type="error",
            data={"message": "Unsupported processor event type", "type": str(type(event))},
        )

    @staticmethod
    def _annotate_segments_with_node_scope(
        segments: Any,
        *,
        node_id: str,
        node_name: str | None,
        parallel_group_id: str | None,
    ) -> Any:
        if not isinstance(segments, list):
            return segments

        annotated: list[Any] = []
        for segment in segments:
            if not isinstance(segment, dict):
                annotated.append(segment)
                continue

            next_segment = clone_json_value(segment)
            if node_id and not next_segment.get("node_id"):
                next_segment["node_id"] = node_id
            if parallel_group_id and not next_segment.get("group_id"):
                next_segment["group_id"] = parallel_group_id
            if node_name and not next_segment.get("node_name"):
                next_segment["node_name"] = node_name
            annotated.append(next_segment)
        return annotated

    def _inject_graph_scope_into_result_metadata(
        self,
        metadata: dict[str, Any] | None,
        *,
        node_id: str,
        processor: Any,
        ctx: "ExecutionContext",
    ) -> dict[str, Any]:
        scoped_metadata = clone_json_value(metadata) if isinstance(metadata, dict) else {}
        scoped_metadata.setdefault("node_id", node_id)
        scoped_metadata.setdefault("node_type", NodeType.PROCESSOR.value)
        execution_id = getattr(ctx, "execution_id", None)
        if execution_id:
            scoped_metadata.setdefault("execution_id", str(execution_id))
            scoped_metadata.setdefault("trace_key", f"execution_id:{execution_id}")
        scoped_metadata.setdefault("processor_id", str(self.get_proc_attr(processor, "processor_id")))
        processor_name = self.get_proc_attr(processor, "name")
        if processor_name and not scoped_metadata.get("processor_name"):
            scoped_metadata["processor_name"] = processor_name

        parallel_group_id = getattr(ctx, "parallel_group_id", None)
        if parallel_group_id:
            scoped_metadata.setdefault("group_id", parallel_group_id)
            scoped_metadata.setdefault("parallel_group_id", parallel_group_id)
            expected_nodes = getattr(ctx, "parallel_expected_nodes", None)
            if expected_nodes and not scoped_metadata.get("parallel_expected_nodes"):
                scoped_metadata["parallel_expected_nodes"] = sorted(str(node) for node in expected_nodes)

        segment_log = scoped_metadata.get("cognitive_segments_log")
        if isinstance(segment_log, list):
            annotated_log: list[Any] = []
            for entry in segment_log:
                if not isinstance(entry, dict):
                    annotated_log.append(clone_json_value(entry))
                    continue
                next_entry = clone_json_value(entry)
                next_entry["segments"] = self._annotate_segments_with_node_scope(
                    next_entry.get("segments"),
                    node_id=node_id,
                    node_name=str(processor_name) if processor_name else None,
                    parallel_group_id=str(parallel_group_id) if parallel_group_id else None,
                )
                annotated_log.append(next_entry)
            scoped_metadata["cognitive_segments_log"] = annotated_log

        materialized_segments = materialize_cognitive_segments_from_metadata(scoped_metadata)
        if materialized_segments:
            annotated_segments = self._annotate_segments_with_node_scope(
                materialized_segments,
                node_id=node_id,
                node_name=str(processor_name) if processor_name else None,
                parallel_group_id=str(parallel_group_id) if parallel_group_id else None,
            )
            scoped_metadata = with_materialized_cognitive_segments(
                scoped_metadata,
                fallback_segments=annotated_segments,
            )
            # Keep the root snapshot explicit even when a legacy segment log exists.
            scoped_metadata["cognitiveSegments"] = annotated_segments

        return scoped_metadata

    def _apply_execution_result(
        self,
        *,
        node_id: str,
        processor: Any,
        processor_metadata: dict[str, Any],
        ctx: "ExecutionContext",
        stream_state: ProcessorStreamState,
    ) -> None:
        executed_processor = self._ensure_executed_processor_entry(
            ctx=ctx,
            processor_metadata=processor_metadata,
        )

        actual_output = self._resolve_actual_output(
            processor=processor,
            final_output=stream_state.final_output,
            processor_text_output=stream_state.processor_text_output,
            result_metadata=stream_state.result_metadata,
        )
        if hasattr(ctx, "update_current_input"):
            ctx.update_current_input(actual_output)
        else:
            ctx.current_input = actual_output

        resolver = ResponseSegmentsResolver()
        merged_config = processor_metadata.get("config", {})
        rs_settings = resolver.resolve(merged_config)
        capture_conf = resolver.get_capture_config(
            rs_settings,
            merged_config,
            self.get_proc_attr(processor, "processor_type", "processor"),
        )
        capture_content = capture_conf.get("content", True)

        if not capture_content:
            logger.debug(
                "[ProcessorNode] content capture disabled for %s, suppressing output in execution log",
                node_id,
            )
            output_for_storage = ""
        elif isinstance(actual_output, str) and len(actual_output) > Config.PIPELINE_MAX_OUTPUT_STORAGE:
            output_for_storage = {
                "__type__": "text_preview",
                "preview": actual_output[: Config.PIPELINE_MAX_OUTPUT_STORAGE],
                "total_chars": len(actual_output),
                "preview_chars": Config.PIPELINE_MAX_OUTPUT_STORAGE,
                "truncated": True,
                "full_output_owner": "processor_final_output",
            }
        else:
            output_for_storage = actual_output

        executed_processor["output"] = output_for_storage
        scoped_metadata = self._inject_graph_scope_into_result_metadata(
            stream_state.result_metadata,
            node_id=node_id,
            processor=processor,
            ctx=ctx,
        )
        stream_state.result_metadata = scoped_metadata
        executed_processor["metadata"] = scoped_metadata
        logger.debug(
            "[GraphExecutor] Set metadata from result_metadata, keys: %s",
            list(scoped_metadata.keys()),
        )

        capture_tool = capture_conf.get("tool", True)
        self._apply_tool_capture_policy(
            executed_processor=executed_processor,
            capture_tool=capture_tool,
        )

    def _resolve_actual_output(
        self,
        *,
        processor: Any,
        final_output: Any,
        processor_text_output: str,
        result_metadata: dict[str, Any] | None = None,
    ) -> Any:
        if self._contains_non_text_content(final_output):
            logger.info(
                "[ProcessorNode] Preserving multimodal output (non-text parts) for processor: %s",
                self.get_proc_attr(processor, "name"),
            )
            return final_output
        if extract_text(final_output).strip():
            return final_output
        # A recursion-owned worker wait intentionally has no final response.
        # Earlier streamed commentary is progress, not a replacement terminal.
        # Graph finalization still verifies processor/ACK/identity authority.
        if is_verified_worker_wait_runtime_yield(result_metadata):
            return final_output
        return processor_text_output or final_output

    def _apply_tool_capture_policy(
        self,
        *,
        executed_processor: dict[str, Any],
        capture_tool: bool,
    ) -> None:
        metadata = executed_processor.get("metadata", {})

        if not capture_tool:
            cognitive_segments = materialize_cognitive_segments_from_metadata(metadata)
            if cognitive_segments:
                original_count = len(cognitive_segments)
                tool_call_count = sum(1 for s in cognitive_segments if s.get("type") == SegmentType.TOOL_CALL)
                if tool_call_count > 0:
                    filtered_segments = [s for s in cognitive_segments if s.get("type") != SegmentType.TOOL_CALL]
                    metadata = with_materialized_cognitive_segments(
                        metadata,
                        fallback_segments=filtered_segments,
                    )
                    logger.info(
                        "[ProcessorNode] Filtered %s tool_call segments from cognitiveSegments (capture.tool=False, %s -> %s)",
                        tool_call_count,
                        original_count,
                        len(filtered_segments),
                    )

        executed_processor["metadata"] = metadata

    def _build_processor_log(
        self,
        *,
        processor: Any,
        ctx: "ExecutionContext",
        final_output: Any,
    ) -> dict[str, Any]:
        processor_config = self.get_proc_attr(processor, "config", {}) or {}
        preview_input = (
            ctx.current_input[: Config.PIPELINE_OUTPUT_PREVIEW_LENGTH]
            if isinstance(ctx.current_input, str)
            else str(ctx.current_input)[: Config.PIPELINE_OUTPUT_PREVIEW_LENGTH]
        )
        # Final output text is owned by ChatMessage.content; do not duplicate in pipeline snapshot.
        return {
            "type": "processor_output",
            "processor_name": self.get_proc_attr(processor, "name"),
            "processor_id": str(self.get_proc_attr(processor, "processor_id")),
            "input": preview_input,
            "step": ctx.current_step,
            "total_steps": ctx.total_steps,
            "is_user_message": False,
            "share_context": processor_config.get("share_context", False),
            "exclude_from_final_context": self.get_proc_attr(processor, "exclude_from_final_context", False),
        }

    @staticmethod
    def _extract_usage_metrics(
        result_metadata: dict[str, Any] | None,
    ) -> tuple[Any, Any, Any, Any]:
        input_tokens = None
        output_tokens = None
        total_tokens = None
        thinking_time_ms = None

        if isinstance(result_metadata, dict):
            usage = result_metadata.get("usage")
            if not isinstance(usage, dict):
                usage = extract_usage_from_metadata(result_metadata)
            if usage:
                input_tokens = usage.get("prompt_tokens")
                if input_tokens is None:
                    input_tokens = usage.get("input_tokens")
                output_tokens = usage.get("completion_tokens")
                if output_tokens is None:
                    output_tokens = usage.get("output_tokens")
                total_tokens = usage.get("total_tokens")
            if "thinking_time_ms" in result_metadata:
                thinking_time_ms = result_metadata["thinking_time_ms"]

        return input_tokens, output_tokens, total_tokens, thinking_time_ms

    async def _emit_completion_events(
        self,
        *,
        node_id: str,
        processor: Any,
        ctx: "ExecutionContext",
        final_output: Any,
        processor_text_output: str,
        processor_execution_time_ms: float,
        input_tokens: Any,
        output_tokens: Any,
        total_tokens: Any,
        thinking_time_ms: Any,
    ) -> AsyncGenerator[ExecutionEvent | dict[str, Any], None]:
        final_output_text = extract_text(final_output)
        if final_output_text and not processor_text_output:
            logger.debug(
                "[GraphExecutor] Emitting processor_output for non-streaming response (len=%s)",
                len(final_output_text),
            )
            # NOTE: processor_output.output is consumed by the chat UI as assistant prose
            # (kait_studio applyStreamBlocksToLastMessage -> content block), not as trace preview.
            # A PREVIEW bound here truncates the user-visible answer, so the answer is bounded
            # only by the storage ceiling; input snapshots keep the preview bound below.
            yield evt.processor_output(
                step=ctx.current_step,
                output=final_output_text[: Config.PIPELINE_MAX_OUTPUT_STORAGE],
                processor_name=self.get_proc_attr(processor, "name"),
                node_id=node_id,
            )
        elif final_output_text and processor_text_output:
            if final_output_text == processor_text_output:
                logger.debug(
                    "[GraphExecutor] Skipping processor_output (already streamed %s chars)",
                    len(processor_text_output),
                )
            else:
                reconcile_output = (
                    final_output_text[len(processor_text_output) :]
                    if final_output_text.startswith(processor_text_output)
                    else final_output_text
                )
                logger.debug(
                    "[GraphExecutor] Emitting processor_output reconcile chunk (streamed=%s, final=%s, emitted=%s)",
                    len(processor_text_output),
                    len(final_output_text),
                    len(reconcile_output),
                )
                yield evt.processor_output(
                    step=ctx.current_step,
                    output=reconcile_output[: Config.PIPELINE_MAX_OUTPUT_STORAGE],
                    processor_name=self.get_proc_attr(processor, "name"),
                    node_id=node_id,
                )

        logger.info(
            "[GraphExecutor] Emitting processor_complete: step=%s, processor=%s, time=%.2fms",
            ctx.current_step,
            self.get_proc_attr(processor, "name"),
            processor_execution_time_ms,
        )
        yield evt.processor_complete(
            step=ctx.current_step,
            processor_name=self.get_proc_attr(processor, "name"),
            execution_time_ms=processor_execution_time_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            thinking_time_ms=thinking_time_ms,
            node_id=node_id,
        )

    async def _handle_execution_exception(
        self,
        *,
        node_id: str,
        processor: Any,
        ctx: "ExecutionContext",
        exc: Exception,
        stream_state: ProcessorStreamState,
        processor_metadata: dict[str, Any] | None = None,
    ) -> AsyncGenerator[ExecutionEvent | dict[str, Any], None]:
        import traceback as tb

        tb_str = tb.format_exc()
        logger.error("프로세서 %s 실행 중 오류: %s", self.get_proc_attr(processor, "name"), exc)
        logger.error("Full traceback:\n%s", tb_str)
        processor_error_event = evt.processor_error(
            step=ctx.current_step,
            error=str(exc),
            processor_name=self.get_proc_attr(processor, "name"),
            node_id=node_id,
            error_type=type(exc).__name__,
            traceback=tb_str,
            processor_type=self.get_proc_attr(processor, "processor_type", "processor"),
        )

        final_val = self._resolve_actual_output(
            processor=processor,
            final_output=stream_state.final_output,
            processor_text_output=stream_state.processor_text_output,
        )
        metadata = clone_json_value(stream_state.result_metadata) if isinstance(stream_state.result_metadata, dict) else {}
        has_preserved_metadata = bool(metadata)
        metadata.update(
            {
                "error": str(exc),
                "error_type": type(exc).__name__,
                "is_partial": self._has_renderable_output(final_val),
                "node_id": node_id,
                "processor_name": self.get_proc_attr(processor, "name"),
            }
        )
        deferred_executed_processor: dict[str, Any] | None = None
        if has_preserved_metadata or self._has_renderable_output(final_val):
            if ctx.executed_processors and ctx.executed_processors[-1].get("step") == ctx.current_step:
                current_executed_processor = ctx.executed_processors[-1]
                deferred_executed_processor = clone_json_value(current_executed_processor)
            elif isinstance(processor_metadata, dict):
                deferred_executed_processor = clone_json_value(processor_metadata)
            else:
                deferred_executed_processor = {
                    "step": ctx.current_step,
                    "output": None,
                    "metadata": {},
                }
            if not isinstance(deferred_executed_processor.get("metadata"), dict):
                deferred_executed_processor["metadata"] = {}
            deferred_executed_processor.setdefault("step", ctx.current_step)
            deferred_executed_processor.setdefault("output", None)
            current_meta = deferred_executed_processor.get("metadata")
            merged_meta = clone_json_value(current_meta) if isinstance(current_meta, dict) else {}
            merged_meta.update(metadata)
            deferred_executed_processor["metadata"] = merged_meta

        deferred_visible_events: list[dict[str, Any]] = [processor_error_event.to_dict()]
        yield build_failed_attempt_state(
            output=final_val if self._has_renderable_output(final_val) else None,
            metadata=metadata if (has_preserved_metadata or self._has_renderable_output(final_val)) else None,
            executed_processor=deferred_executed_processor,
            visible_events=deferred_visible_events,
        )
