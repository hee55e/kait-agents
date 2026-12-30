"""One-shot execution responsibilities for pipeline orchestrator."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.enums import SSEEventType
from kait_os_main.core.common.events import EventType
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger("kait_os_main.core.orchestration.pipeline_orchestrator")


class PipelineOrchestratorOneShotMixin:
    async def process_one_shot(
        self,
        db,
        ai_instance_id: UUID,
        prompt: str,
        unit_of_work=None,
        override_system_prompt: str | None = None,
        session_id: UUID | None = None,
        attachments: list[Any] | None = None,
        input_type: str = "text",
        world_session_id: UUID | None = None,
        start_node_id: str | None = None,
        filter_params: dict[str, Any] | None = None,
        request_input_data: dict[str, Any] | None = None,
    ) -> str:
        """
        단턴 실행 (Binding AI 등) - stream_turn을 래핑하여 결과 반환
        ExecutionEvent 객체를 직접 처리하여 SSE 파싱 불확실성을 제거합니다.

        Features:
        - Per-node token tracking to prevent duplication (tokens supersede chunks for same node)
        - Preserves multi-node output order
        """
        effective_filter_params = dict(filter_params) if isinstance(filter_params, dict) else None
        override_filter_params = self._build_one_shot_filter_params(override_system_prompt=override_system_prompt)
        if override_filter_params:
            if effective_filter_params is None:
                effective_filter_params = {}
            effective_filter_params.update(override_filter_params)

        response_text = ""
        stream_error: str | None = None
        node_outputs: dict[str, str] = {}
        token_nodes: set[str] = set()

        async for event in self.stream_turn(
            db=db,
            unit_of_work=unit_of_work,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            user_input=prompt,
            input_type=input_type,
            attachments=attachments,
            world_session_id=world_session_id,
            start_node_id=start_node_id,
            filter_params=effective_filter_params,
            request_input_data=request_input_data,
            yield_original_event=True,
        ):
            if self._looks_like_execution_event(event):
                final_res = self._accumulate_one_shot_execution_event(
                    event=event,
                    node_outputs=node_outputs,
                    token_nodes=token_nodes,
                )
                if final_res is not None:
                    response_text = final_res
                    break
                continue

            parsed = self._parse_one_shot_sse_event(event)
            if parsed.get("stream_error"):
                stream_error = parsed["stream_error"]
                break
            if "final_response" in parsed:
                response_text = parsed["final_response"]
                break

        if stream_error:
            raise RuntimeError(f"One-shot pipeline failed: {stream_error}")

        if not response_text:
            response_text = "".join(node_outputs.values())
        if not response_text:
            raise RuntimeError("One-shot pipeline returned no response")

        return response_text

    @staticmethod
    def _build_one_shot_filter_params(*, override_system_prompt: str | None) -> dict[str, str] | None:
        if not override_system_prompt:
            return None
        return {"override_system_prompt": override_system_prompt}

    @staticmethod
    def _format_one_shot_final_response(final_res: Any) -> str:
        if isinstance(final_res, (dict, list)):
            return json.dumps(final_res, ensure_ascii=False)
        return str(final_res)

    def _parse_one_shot_sse_event(self, raw_event: Any) -> dict[str, Any]:
        payload = sse.parse_event_data(raw_event)
        if not payload:
            return {}

        event_name = str(payload.get("event", "")).strip()
        data = payload.get("data")

        if event_name == SSEEventType.ERROR.value:
            if isinstance(data, dict):
                message = str(data.get("message") or data.get("error") or data)
            else:
                message = str(data or "Unknown stream error")
            return {"stream_error": message}

        is_idle_status_event = (
            event_name == EventType.PIPELINE_STATUS_UPDATE.value
            and isinstance(data, dict)
            and str(data.get("status") or data.get("pipeline_status") or "").strip().lower() == "idle"
        )

        if (
            event_name in {
                SSEEventType.PROCESSOR_COMPLETE.value,
                SSEEventType.PIPELINE_END.value,
            }
            or is_idle_status_event
        ) and isinstance(data, dict):
            final_res = data.get("final_response")
            if final_res is not None:
                return {"final_response": self._format_one_shot_final_response(final_res)}

        return {}

    def _accumulate_one_shot_execution_event(
        self,
        *,
        event: Any,
        node_outputs: dict[str, str],
        token_nodes: set[str],
    ) -> str | None:
        node_id = event.node_id or "unknown"
        event_type = self._normalize_event_type_value(event.event_type)

        if event_type == EventType.LLM_TOKEN.value:
            if node_id not in token_nodes:
                if node_id in node_outputs:
                    node_outputs[node_id] = ""
                token_nodes.add(node_id)

            content = event.data.get("content", "")
            if content:
                node_outputs[node_id] = node_outputs.get(node_id, "") + content
            return None

        if event_type == EventType.CONTENT_CHUNK.value:
            if node_id not in token_nodes:
                content = event.data.get("content", "")
                if content:
                    node_outputs[node_id] = node_outputs.get(node_id, "") + content
            return None

        if event_type == EventType.PIPELINE_END.value:
            final_res = event.data.get("final_response")
            if final_res is None:
                return None
            return self._format_one_shot_final_response(final_res)

        return None
