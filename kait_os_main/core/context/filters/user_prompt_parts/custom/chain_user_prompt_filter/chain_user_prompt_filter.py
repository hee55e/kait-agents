"""Chain-style User Prompt filter.

이 필터는 PipelineHistoryFilter의 가시성 규칙을 응용해
이전 프로세서 출력(또는 직전 단계)을 사용자 입력 파트로 재구성한다.
LLM이 순차 체인처럼 앞선 단계의 답변을 바로 이어받도록 할 때 사용.
"""

import logging
from typing import Any

from kait_os_main.core.common.content import extract_text, to_content_parts
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.context.filters.visibility import filter_execution_logs_by_visibility
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class ChainUserPromptFilter(BaseContextFilter):
    """Pipeline-style chaining filter for user prompt slots."""
    filter_type = "chain_user_prompt"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """Builds a sequential input from previous processor outputs."""
        original_input = pipeline_state.get("original_user_input")
        execution_logs = pipeline_state.get("execution_logs", [])
        current_step = pipeline_state.get("current_step", 1)

        if current_step <= 1 and not original_input:
            return []

        visibility = self._get_visibility_config(processor)
        mode = visibility.get("mode", "previous_only")
        show_outputs = visibility.get("show_processor_outputs", True)

        chain_chunks: list[str] = []
        if show_outputs and execution_logs:
            visible_logs = self._filter_outputs_by_visibility(execution_logs, current_step, mode)
            chain_chunks = self._format_chain_blocks(visible_logs)

        if not chain_chunks and not original_input:
            return []

        content_parts: list[dict[str, Any]] = []

        # 먼저 사용자 원본 입력을 유지 (체인의 첫번째 입력)
        if original_input:
            content_parts.extend(to_content_parts(original_input))

        # 이어서 앞선 프로세서 출력들을 체인 형태로 추가
        for chunk in chain_chunks:
            content_parts.append({"type": "text", "text": chunk})

        if not content_parts:
            return []

        metadata = {
            "source": "ChainUserPromptFilter",
            "visibility_mode": mode,
            "generated_at": utc_now_iso(),
        }

        logger.info(
            "[ChainUserPromptFilter] built %s content parts (mode=%s)",
            len(content_parts),
            mode,
        )

        return [
            ContextPart(
                type="user_prompt",
                content=content_parts,
                metadata=metadata,
            )
        ]

    @staticmethod
    def _get_visibility_config(processor: Any) -> dict[str, Any]:
        """
        필터 설정 추출

        우선순위:
        1. processor.config.chain_user_prompt_filter (canonical)
        """
        config = getattr(processor, "config", {}) or {}
        if not isinstance(config, dict):
            return {}

        canonical_config = config.get("chain_user_prompt_filter")
        if isinstance(canonical_config, dict):
            return canonical_config

        return {}

    @staticmethod
    def _filter_outputs_by_visibility(
        execution_logs: list[dict[str, Any]],
        current_step: int,
        mode: str,
    ) -> list[dict[str, Any]]:
        """Copy of the pipeline-history visibility semantics."""
        return filter_execution_logs_by_visibility(
            execution_logs,
            current_step,
            mode,
            allowed_types={"processor_output"},
            normalize_mode=True,
        )

    @staticmethod
    def _format_chain_blocks(outputs: list[dict[str, Any]]) -> list[str]:
        if not outputs:
            return []

        blocks: list[str] = []
        for log in outputs:
            step_num = log.get("step", "?")
            processor_name = log.get("processor_name") or f"Step {step_num}"
            raw_output = log.get("output")
            if not raw_output and log.get("content") is not None:
                raw_output = extract_text(log.get("content"))

            if not raw_output:
                continue

            header = f"\n[Chain Step {step_num} - {processor_name}]\n"
            blocks.append(header + str(raw_output))

        return blocks
