"""
Pipeline History Filter - Graph 파이프라인의 실행 히스토리 추적

핵심 기능: 파이프라인의 순차 실행 흐름을 History 메시지 형태로 제공
위치: History Parts (대화 히스토리와 동일한 레벨)
용도: Graph AI에서 전체 파이프라인 맥락 제공 (멀티모달 지원)

차이점:
- Pipeline Filter (system_prompt_parts): 가시성 제어, 텍스트 요약
- Pipeline History Filter (history_parts): 실제 히스토리, 멀티모달 지원

사용 시나리오:
- Final 노드에서 전체 파이프라인 흐름 파악
- 디버깅 및 로깅
- 복잡한 워크플로우의 맥락 이해
"""

import logging
from typing import Any

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


class PipelineHistoryFilter(BaseContextFilter):
    """
    Graph 파이프라인의 실행 히스토리를 History 메시지 배열로 제공

    특징:
    1. 순차 배열 추적: Step 1 → Step 2 → Step 3 순서 유지
    2. 멀티모달 지원: 이미지, 파일 등 원본 그대로 포함
    3. History 메시지 형태: role="assistant" 메시지들의 배열
    4. 각 단계의 프로세서 이름, 출력, 메타데이터 포함

    설정:
    - include_tool_nodes: Tool 노드 출력 포함 여부 (기본: True)
    - include_metadata: 단계 번호, 프로세서 이름 등 메타데이터 포함 (기본: True)
    - max_steps: 최대 히스토리 길이 (기본: None = 무제한)
    """
    filter_type = "pipeline_history"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """
        파이프라인 실행 히스토리를 History 메시지 배열로 반환

        Returns:
            ContextPart with type="chat_history_messages" containing message array
        """
        execution_logs = pipeline_state.get("execution_logs", [])
        current_step = pipeline_state.get("current_step", 1)

        # 첫 번째 노드는 히스토리 없음
        if current_step <= 1:
            return []

        # 설정 가져오기
        config = self._get_config(processor)
        include_tool_nodes = config.get("include_tool_nodes", True)
        include_metadata = config.get("include_metadata", True)
        max_steps = config.get("max_steps", None)

        # 히스토리 메시지 생성
        history_messages = self._build_history_messages(
            execution_logs, current_step, include_tool_nodes, include_metadata, max_steps
        )

        if not history_messages:
            return []

        logger.info(f"[PipelineHistoryFilter] Built {len(history_messages)} history messages")

        # History ContextPart 반환
        return [ContextPart(type="chat_history_messages", content=history_messages)]

    def _get_config(self, processor) -> dict:
        """
        프로세서 설정에서 필터 config 추출

        Looks for config in this order:
        1. processor.config.pipeline_history_config (canonical)
        """
        if not processor or not hasattr(processor, "config"):
            return {}

        config = processor.config if isinstance(processor.config, dict) else {}
        if not isinstance(config, dict):
            return {}

        canonical_config = config.get("pipeline_history_config")
        if isinstance(canonical_config, dict):
            return canonical_config

        return {}

    def _build_history_messages(
        self,
        execution_logs: list[dict],
        current_step: int,
        include_tool_nodes: bool,
        include_metadata: bool,
        max_steps: int | None,
    ) -> list[dict]:
        """
        실행 로그로부터 History 메시지 배열 생성

        형식:
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Step 1 (Data_Loader): ..."},
                    {"type": "image_url", "image_url": {"url": "..."}}
                ]
            },
            ...
        ]
        """
        # 이전 단계 출력만 추출
        all_outputs = [log for log in execution_logs if log.get("step", 0) < current_step]

        # Tool 노드 필터링
        if not include_tool_nodes:
            all_outputs = [log for log in all_outputs if log.get("type") != "tool_output"]
        else:
            # processor_output 또는 tool_output만
            all_outputs = [log for log in all_outputs if log.get("type") in ["processor_output", "tool_output"]]

        # Step 순서대로 정렬
        all_outputs.sort(key=lambda x: x.get("step", 0))

        # 최대 길이 제한
        if max_steps and len(all_outputs) > max_steps:
            all_outputs = all_outputs[-max_steps:]

        # 각 단계를 History 메시지로 변환
        history_messages = []
        for log in all_outputs:
            message = self._log_to_message(log, include_metadata)
            if message:
                history_messages.append(message)

        return history_messages

    def _log_to_message(self, log: dict, include_metadata: bool) -> dict | None:
        """
        단일 실행 로그를 History 메시지로 변환

        Returns:
            {"role": "assistant", "content": [...]}
        """
        log_type = log.get("type")
        step_num = log.get("step", 0)
        processor_name = log.get("processor_name", "Unknown")
        output = log.get("output")

        if not output:
            return None

        content_parts = []

        # 메타데이터 헤더 (선택적)
        if include_metadata:
            if log_type == "tool_output":
                tool_name = log.get("tool_name", "Unknown Tool")
                header = f"[Step {step_num}] Tool: {tool_name}"
            else:
                header = f"[Step {step_num}] {processor_name}"

            content_parts.append({"type": "text", "text": header})

        # 출력 내용 처리
        if isinstance(output, str):
            # 텍스트 출력
            content_parts.append({"type": "text", "text": output})

        elif isinstance(output, dict):
            # 구조화된 출력 (멀티모달 가능)
            self._add_structured_output(content_parts, output)

        elif isinstance(output, list):
            # 이미 content parts 형태
            content_parts.extend(output)

        else:
            # 기타 타입
            content_parts.append({"type": "text", "text": str(output)})

        return {"role": "assistant", "content": content_parts}

    def _add_structured_output(self, content_parts: list[dict], output: dict):
        """
        구조화된 출력(Dict)을 content parts로 변환

        멀티모달 데이터 처리:
        - content: UCF content parts (신규 canonical)
        - image_url: 이미지 URL
        - file_url: 파일 URL
        - text: 텍스트 내용
        - 기타 필드: JSON으로 표시
        """
        content_value = output.get("content")
        if isinstance(content_value, list):
            for part in content_value:
                if isinstance(part, dict):
                    content_parts.append(part)
                elif isinstance(part, str) and part.strip():
                    content_parts.append({"type": "text", "text": part})
            return

        if isinstance(content_value, str) and content_value.strip():
            content_parts.append({"type": "text", "text": content_value})
            return

        # 이미지가 있으면 추가
        if "image_url" in output:
            content_parts.append({"type": "image_url", "image_url": {"url": output["image_url"]}})

        # 파일이 있으면 추가 (향후 지원)
        if "file_url" in output:
            content_parts.append({"type": "text", "text": f"File: {output['file_url']}"})

        # 텍스트 내용이 있으면 추가
        if "text" in output:
            content_parts.append({"type": "text", "text": output["text"]})

        # 나머지 데이터는 JSON으로
        other_data = {k: v for k, v in output.items() if k not in ["image_url", "file_url", "text"]}

        if other_data:
            import json

            content_parts.append(
                {"type": "text", "text": f"Data: {json.dumps(other_data, ensure_ascii=False, indent=2)}"}
            )
