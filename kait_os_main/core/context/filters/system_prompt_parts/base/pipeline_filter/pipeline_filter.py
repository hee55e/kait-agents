# 파일명: core/context/filters/system_prompt_parts/base/pipeline_filter/pipeline_filter.py
"""
Pipeline Filter - 그래프 파이프라인의 프로세서 간 가시성 제어

핵심 기능: 각 프로세서가 파이프라인의 이전 단계들을 얼마나 볼 수 있는지 제어
용도: Graph AI (n8n 스타일 자동화)에서 데이터 흐름 제어
위치: System Prompt Parts (파이프라인 구조 정보 제공)

⚠️ 주의: 이 필터는 Graph AI 전용입니다!
대화형 AI는 history_parts의 chat_history_filter를 사용하세요.
"""

import logging
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.tool_activity import (
    extract_tool_activity_from_metadata_payload,
    get_tool_result,
)
from kait_os_main.core.common.tool_result_summary import summarize_tool_result
from kait_os_main.core.context.filters.visibility import filter_execution_logs_by_visibility
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.text_truncation import truncate_text_middle

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class PipelineFilter(BaseContextFilter):
    """
    가시성 모드 설명:
    1. all: 모든 이전 단계 보기 (디버깅, 전체 맥락 필요시)
    2. true_only: share_context=true인 단계만 + 직전 (선택적 협업)
    3. previous_only: 직전 단계만 (순차 체인) - Graph AI 기본값
    4. none: 아무것도 안 봄 (독립 실행)

    사용 예시:
    - Graph Entry Node: mode="none" (이전 노드 없음)
    - Graph Intermediate Node: mode="previous_only" (직전 단계 중심)
    - Graph Final Node: mode="all" (전체 파이프라인 종합)
    """
    filter_type = "pipeline"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """
        이전 프로세서 출력을 필터링하여 반환

        NOTE: Filter activation is controlled by presence in perception_pipeline.
        If this filter is in the pipeline, it will run.
        """

        # 1. 기본 정보 추출
        execution_logs = pipeline_state.get("execution_logs", [])
        current_step = pipeline_state.get("current_step", 1)

        # 첫 번째 프로세서는 이전 출력이 없음
        if current_step <= 1:
            return []

        # 2. 설정 가져오기
        filter_config = self._get_filter_config(processor)
        visibility_mode = filter_config.get("mode", "all")
        show_tool_calls = filter_config.get("show_tool_calls", True)

        # 3. 가시성 모드에 따라 필터링
        visible_outputs = self._filter_outputs_by_visibility(execution_logs, current_step, visibility_mode)

        if not visible_outputs:
            logger.debug(f"[PipelineFilter] No visible outputs for mode={visibility_mode}")
            return []

        # 4. 출력 포맷팅
        context_parts = self._format_processor_outputs(visible_outputs)

        # 5. 도구 호출 기록 추가 (필요시)
        if show_tool_calls:
            tool_context = self._format_tool_calls(visible_outputs, execution_logs)
            if tool_context:
                context_parts.append(tool_context)

        content = "\n".join(context_parts)
        if not content:
            return []

        logger.info(f"[PipelineFilter] Added {len(visible_outputs)} processor outputs (mode={visibility_mode})")

        return [ContextPart(type="system_prompt", content=content, metadata={"source_filter": "pipeline_filter"})]

    def _get_filter_config(self, processor) -> dict:
        """
        필터 설정 추출

        Looks for config in this order:
        1. processor.config.pipeline_filter_config (canonical)
        """
        if not processor:
            return {}

        processor_config = getattr(processor, "config", {}) or {}
        if not isinstance(processor_config, dict):
            return {}

        filter_config = processor_config.get("pipeline_filter_config")
        if isinstance(filter_config, dict):
            return filter_config

        return {}

    def _filter_outputs_by_visibility(self, execution_logs: list[dict], current_step: int, mode: str) -> list[dict]:
        """
        가시성 모드별 필터링 로직

        Returns:
            필터링된 프로세서 출력 리스트
        """
        return filter_execution_logs_by_visibility(
            execution_logs,
            current_step,
            mode,
            allowed_types={"processor_output", "tool_output"},
        )

    def _format_processor_outputs(self, outputs: list[dict]) -> list[str]:
        """프로세서 출력을 읽기 쉬운 형태로 포맷팅"""
        if not outputs:
            return []

        parts = ["\n[Previous Processor Outputs]"]

        for log in outputs:
            step_num = log.get("step", 0)
            processor_name = log.get("processor_name", f"단계 {step_num}")
            output = log.get("output", "")
            if not output and log.get("content") is not None:
                output = extract_text(log.get("content"))

            # 단계 정보
            parts.append(f"\n{step_num}번 응답:")
            if processor_name != f"단계 {step_num}":
                parts.append(f"({processor_name})")

            # 출력 내용 (길이 제한)
            if output:
                MAX_LENGTH = 10000
                if len(output) > MAX_LENGTH:
                    parts.append(truncate_text_middle(output, max_chars=MAX_LENGTH))
                else:
                    parts.append(output)

        return parts

    def _format_tool_calls(self, processor_outputs: list[dict], execution_logs: list[dict]) -> str:
        """도구 호출 기록 포맷팅"""
        all_tool_logs = []

        # 1. 프로세서 출력 canonical_turn_transcript 기반 도구 활동
        for output_log in processor_outputs:
            metadata = output_log.get("metadata") if isinstance(output_log.get("metadata"), dict) else {}
            tool_logs = extract_tool_activity_from_metadata_payload(metadata)
            for tool_log in tool_logs:
                if tool_log.get("tool_name") and tool_log.get("tool_name") != "_ai_response":
                    all_tool_logs.append(tool_log)

        # 2. 별도로 기록된 도구 로그
        separate_logs = [
            log
            for log in execution_logs
            if log.get("tool_name") and log.get("type") != "processor_output" and log.get("tool_name") != "_ai_response"
        ]
        all_tool_logs.extend(separate_logs)

        if not all_tool_logs:
            return ""

        # 포맷팅
        parts = ["\n[도구 사용 기록]"]
        for i, log in enumerate(all_tool_logs, 1):
            tool_name = log.get("tool_name", "unknown")
            tool_args = log.get("tool_args", {})
            output_summary = get_tool_result(log)

            parts.append(f"\n[#{i} 도구: {tool_name}]")
            if tool_args:
                parts.append(f"  인수: {tool_args}")
            if output_summary:
                parts.append(f"  결과: {summarize_tool_result(output_summary, max_len=30000)}")

        return "\n".join(parts)
