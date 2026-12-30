from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from kait_os_main.utils.json_utils import clone_json_value

from ...execution.context_keys import (
    INTERRUPT_REQUESTED,
    NODE_OUTPUTS,
    PIPELINE_EXECUTION_CONTEXT,
    PIPELINE_STATE_RUN_CACHE,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from kait_os_main.core.orchestration.graph.execution_context import ExecutionContext


class ExecutionContextRuntimeMixin:
    """Core runtime state behavior for ExecutionContext."""

    @staticmethod
    def deep_merge_dicts(d1: dict[str, Any], d2: dict[str, Any]) -> dict[str, Any]:
        """두 딕셔너리를 재귀적으로 병합 (d2 우선, None은 무시)."""
        if not d1:
            return d2 or {}
        if not d2:
            return d1 or {}

        merged = d1.copy()
        for key, value in d2.items():
            if value is None:
                continue

            if key in merged and isinstance(merged.get(key), dict) and isinstance(value, dict):
                merged[key] = ExecutionContextRuntimeMixin.deep_merge_dicts(merged[key], value)
            elif key == "grounding_chunks" and isinstance(merged.get(key), list) and isinstance(value, list):
                existing_uris = {
                    item["web"]["uri"]
                    for item in merged.get(key, [])
                    if isinstance(item, dict)
                    and "web" in item
                    and isinstance(item.get("web"), dict)
                    and "uri" in item["web"]
                }
                for item in value:
                    if (
                        isinstance(item, dict)
                        and "web" in item
                        and isinstance(item.get("web"), dict)
                        and "uri" in item["web"]
                        and item["web"]["uri"] not in existing_uris
                    ):
                        merged[key].append(item)
            elif key == "grounding_supports" and isinstance(merged.get(key), list) and isinstance(value, list):
                merged[key].extend(value)
            else:
                merged[key] = value
        return merged

    def update_current_input(self, new_input: Any, metadata: dict[str, Any] | None = None) -> None:
        """현재 입력/메타데이터 업데이트"""
        self.current_input = new_input
        if metadata:
            if self.current_metadata:
                self.current_metadata = self.deep_merge_dicts(self.current_metadata, metadata)
            else:
                self.current_metadata = metadata

    def ensure_node_outputs(self) -> dict[str, Any]:
        return self.ensure_cache_dict(NODE_OUTPUTS)

    def get_node_outputs(self) -> dict[str, Any]:
        return self.get_cache(NODE_OUTPUTS, {})

    async def set_node_output(self, node_id: str, value: Any) -> None:
        async with self._lock:
            outputs = self.ensure_cache_dict(NODE_OUTPUTS)
            outputs[node_id] = value
            self.traces.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "sequence": self.next_sequence(),
                    "event": "node_output_saved",
                    "node_id": node_id,
                    "details": {"output_preview": str(value)[:100]},
                }
            )

    def get_node_output(self, node_id: str) -> Any | None:
        return self.get_cache(NODE_OUTPUTS, {}).get(node_id)

    def get_cache(self, key: str, default: Any = None) -> Any:
        return self.run_cache.get(key, default)

    def set_cache(self, key: str, value: Any) -> None:
        self.run_cache[key] = value

    def pop_cache(self, key: str, default: Any = None) -> Any:
        return self.run_cache.pop(key, default)

    def delete_cache(self, key: str) -> Any:
        return self.run_cache.pop(key, None)

    def has_cache_key(self, key: str) -> bool:
        return key in self.run_cache

    def has_cache(self) -> bool:
        return bool(self.run_cache)

    def cache_dict(self) -> dict[str, Any]:
        return self.run_cache

    def ensure_cache_dict(self, key: str) -> dict[str, Any]:
        value = self.run_cache.get(key)
        if not isinstance(value, dict):
            value = {}
            self.run_cache[key] = value
        return value

    def cache_items(self):
        return self.run_cache.items()

    def get_await_outputs(self, node_id: str | None = None) -> dict[str, Any]:
        target = node_id or self.current_node_id
        if not target:
            return {}
        return self.await_received.get(target, {})

    def set_interrupt_request(self, interrupt_info: dict[str, Any]) -> None:
        self.set_cache(INTERRUPT_REQUESTED, interrupt_info)

    def get_interrupt_request(self) -> dict[str, Any]:
        return self.get_cache(INTERRUPT_REQUESTED, {})

    def increment_step(self) -> int:
        self.current_step += 1
        return self.current_step

    def is_max_steps_reached(self) -> bool:
        return self.current_step >= self.max_steps

    def get_last_output(self) -> Any | None:
        if not self.accumulated_logs:
            return None
        last_log = self.accumulated_logs[-1]
        if "raw_output" in last_log:
            return last_log.get("raw_output")
        return last_log.get("output")

    def get_pipeline_state(self, include_cache: bool = True, include_context: bool = True) -> dict[str, Any]:
        state = {
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "user_id": self.user_id,
            "execution_id": self.execution_id,
            "turn_id": self.turn_id,
            "input_type": self.input_type,
            "current_input": self.current_input,
            "original_user_input": self.initial_input,
            "current_step": self.current_step,
            "total_steps": self.total_steps,
            "pipeline_graph": self.pipeline_graph,
            "processor_map": self.processor_map,
            "attachments": self.attachments,
            "execution_logs": self.accumulated_logs,
            "previous_output": self.get_last_output(),
            "conversation_timestamps": self.conversation_timestamps,
            "world_session_id": self.world_session_id,
            "parsed_attachments": self.parsed_attachments,
        }
        if include_context:
            state[PIPELINE_EXECUTION_CONTEXT] = self
        if include_cache:
            state[PIPELINE_STATE_RUN_CACHE] = self.run_cache
        if self.filter_params:
            from kait_os_main.core.orchestration.graph.execution.context_keys import (
                merge_filter_params_preserving_runtime_authority,
            )

            merge_filter_params_preserving_runtime_authority(state, self.filter_params)
        if self.request_input_data:
            state.setdefault("execution_input_data", self.request_input_data)
            state.setdefault("input_data", self.request_input_data)

            current_turn_user_message_id = self.request_input_data.get("current_turn_user_message_id")
            if current_turn_user_message_id not in (None, ""):
                state["current_turn_user_message_id"] = str(current_turn_user_message_id)
            request_metadata = self.request_input_data.get("metadata")
            if isinstance(request_metadata, dict):
                state["request_metadata"] = request_metadata
        return state

    def create_processor_metadata(self, processor: Any, step: int) -> dict[str, Any]:
        is_terminal = step == self.total_steps

        def _get(p: Any, attr: str, default: Any = None):
            if isinstance(p, dict):
                return p.get(attr, default)
            if p is None:
                return default
            raw_dict = getattr(p, "__dict__", None)
            if isinstance(raw_dict, dict) and attr in raw_dict:
                return raw_dict.get(attr, default)
            try:
                return getattr(p, attr)
            except Exception:
                return default

        p_name = _get(processor, "name")
        return {
            "step": step,
            "processor_id": str(_get(processor, "processor_id")),
            "name": p_name,
            "processor_name": p_name,
            "description": _get(processor, "description"),
            "type": _get(processor, "processor_type"),
            "is_terminal": is_terminal,
            "entity_type": "ai" if is_terminal else "processor",
            "output": None,
            "full_context": {},
            # Finalizer 판단용 최소 config는 NodeExecutor.build_config_for_finalizer()에서 별도 주입한다.
            # 기본 스냅샷에 원본 processor.config를 넣지 않아 민감정보 누수를 차단한다.
            "config": {},
        }

    def copy(self) -> "ExecutionContext":
        """깊은 복사본 생성 (병렬 실행용)"""
        from kait_os_main.core.orchestration.graph.execution_context import ExecutionContext

        return ExecutionContext(
            session_id=self.session_id,
            ai_instance_id=self.ai_instance_id,
            input_type=self.input_type,
            user_id=self.user_id,
            execution_id=self.execution_id,
            turn_id=self.turn_id,
            user=self.user,
            execution_log_service=self.execution_log_service,
            current_input=self.current_input,
            current_metadata=clone_json_value(self.current_metadata) if self.current_metadata else None,
            initial_input=self.initial_input,
            current_step=self.current_step,
            total_steps=self.total_steps,
            current_node_id=self.current_node_id,
            pipeline_graph=clone_json_value(self.pipeline_graph),
            processor_map=self.processor_map,
            processor_names=clone_json_value(self.processor_names),
            accumulated_logs=clone_json_value(self.accumulated_logs),
            executed_processors=clone_json_value(self.executed_processors),
            attachments=clone_json_value(self.attachments) if self.attachments else None,
            run_cache=clone_json_value(self.run_cache),
            max_steps=self.max_steps,
            world_session_id=self.world_session_id,
            return_stack=clone_json_value(self.return_stack),
            _selected_route_command=clone_json_value(self._selected_route_command)
            if self._selected_route_command
            else None,
            output_segments=clone_json_value(self.output_segments),
            parallel_group_id=self.parallel_group_id,
            parallel_expected_nodes=set(self.parallel_expected_nodes) if self.parallel_expected_nodes else None,
            parallel_source=self.parallel_source,
            base_context=clone_json_value(self.base_context),
            registry_snapshots=dict(self.registry_snapshots) if self.registry_snapshots else {},
            filter_params=clone_json_value(self.filter_params) if self.filter_params else None,
            request_input_data=clone_json_value(self.request_input_data) if self.request_input_data else None,
            conversation_timestamps=clone_json_value(self.conversation_timestamps),
            parsed_attachments=clone_json_value(self.parsed_attachments),
            _lock=asyncio.Lock(),
            traces=clone_json_value(self.traces),
            await_dependencies=clone_json_value(self.await_dependencies),
            await_received=clone_json_value(self.await_received),
        )

    def __str__(self) -> str:
        session_preview = self.session_id[:8] if len(self.session_id) > 8 else self.session_id
        return (
            f"ExecutionContext(session={session_preview}..., "
            f"step={self.current_step}/{self.total_steps}, "
            f"processors={len(self.executed_processors)})"
        )

    def should_persist_checkpoint(self, node_data: dict[str, Any] | None = None) -> bool:
        """현재 상태에서 체크포인트 저장 필요 여부 판단."""
        is_terminal = None
        if node_data:
            is_terminal = node_data.get("isTerminal")
            if is_terminal is None and "data" in node_data:
                is_terminal = node_data["data"].get("isTerminal")
            if is_terminal is False:
                return False
        return True
