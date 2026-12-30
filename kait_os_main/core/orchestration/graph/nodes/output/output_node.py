"""
Output Node Executor - 그래프 출력 노드

Output 노드의 역할:
1. **터미널 노드**: 그래프의 명시적 종료점 역할 (필수는 아님)
2. **출력 포맷팅**: 최종 결과를 특정 형식으로 변환 (JSON, Markdown 등)
3. **출력 제어**: persist, stream 여부 결정
4. **다중 출력 지원**: 여러 Output 노드를 통해 다중 출력 경로 지원

설계 원칙:
- Output 노드는 다른 노드와 동일하게 실행됨 (특수 처리 없음)
- config를 통해 출력 동작을 제어
- 없으면 마지막 노드 출력이 자동으로 final_response가 됨
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.segment import create_segment
from kait_os_main.core.config import Config

from ...events import event as evt
from ...internal_events import build_output_update
from ..base import NodeExecutor

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


# =============================================================================
# Output Node Type Detection
# =============================================================================

# Single Source of Truth: NodeType Enum
OUTPUT_NODE_TYPES = frozenset(
    {
        NodeType.OUTPUT.value,
        NodeType.OUTPUT_GATE.value,
        "output_node",  # 레거시 alias (하위 호환성)
    }
)


def is_output_node(node_data: dict[str, Any]) -> bool:
    """노드가 Output 타입인지 확인.

    이 함수는 **터미널 노드 판단**에만 사용됩니다.
    Output 노드도 다른 노드와 동일하게 실행됩니다.
    """
    node_type = str(node_data.get("type") or "").strip().lower()
    return node_type in OUTPUT_NODE_TYPES


# =============================================================================
# Output Format Enum
# =============================================================================


class OutputFormat:
    """출력 포맷 상수"""

    PASSTHROUGH = "passthrough"  # 입력을 그대로 출력 (기본)
    JSON = "json"  # JSON 형식으로 변환
    MARKDOWN = "markdown"  # Markdown 형식으로 변환
    TEXT = "text"  # 순수 텍스트 추출


# =============================================================================
# Output Node Executor
# =============================================================================


class OutputNodeExecutor(NodeExecutor):
    """
    Output Node Executor - 그래프 출력 노드 실행기

    config 구조:
    {
        "format": "passthrough" | "json" | "markdown" | "text",
        "persist": true,              # 결과를 저장할지 여부
        "stream": true,               # 스트리밍 출력 여부
        "label": "출력 라벨",         # UI 표시용 라벨
        "description": "설명",        # 출력 설명
        "template": "결과: ${input}", # 출력 템플릿 (선택적)
        "fields": ["field1", "field2"], # JSON에서 추출할 필드 (선택적)
    }

    동작:
    1. 입력 데이터를 config.format에 따라 변환
    2. config.template이 있으면 템플릿 적용
    3. OutputSegment 생성 (persist/stream 설정 적용)
    4. 이벤트 emit 및 output_update 반환
    """

    HANDLED_TYPES = {NodeType.OUTPUT, NodeType.OUTPUT_GATE}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """output/output_gate 노드 타입 처리"""
        return is_output_node(node_data)

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        Output 노드 실행

        1. 입력 포맷팅
        2. OutputSegment 생성
        3. 이벤트 emit
        """
        node_name = self.resolve_node_name(node_data, f"Output_{node_id}")
        config = node_data.get("config") or {}

        # 설정 추출
        output_format = config.get("format", OutputFormat.PASSTHROUGH)
        persist = config.get("persist", True)
        stream = config.get("stream", True)
        template = config.get("template")
        fields = config.get("fields", [])
        label = config.get("label", node_name)
        description = config.get("description", "")

        logger.info(
            "[OutputNode] Step %s: Output Node '%s' (format=%s, persist=%s)", step, node_id, output_format, persist
        )

        # 시작 이벤트
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=description or f"Output: {label}",
            is_terminal=True,  # Output 노드는 터미널
            node_id=node_id,
            processor_type=NodeType.OUTPUT.value,
            sequence=ctx.next_sequence(),
        )

        try:
            # 입력 가져오기
            input_data = ctx.current_input

            # 포맷 변환
            formatted_output = self._format_output(
                input_data=input_data,
                output_format=output_format,
                template=template,
                fields=fields,
            )

            # OutputSegment 생성
            segment = create_segment(
                segment_type="content",  # output은 content 타입
                content=self.safe_truncate(formatted_output, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                persist=persist,
                stream=stream,
                step=step,
                node_id=node_id,
                processor_name=node_name,
                group_id=ctx.parallel_group_id,
            )
            await ctx.add_output_segment(segment)

            # 노드 출력 저장
            await ctx.set_node_output(node_id, formatted_output)

            # 로그 기록
            output_log = {
                "type": "output_node",
                "node_name": node_name,
                "format": output_format,
                "input": self.safe_truncate(input_data, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                "output": self.safe_truncate(formatted_output, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "is_user_message": False,
            }
            await ctx.add_log(output_log)

            # executed_processors 기록
            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"output_{node_id}",
                    "step": step,
                    "output": self.safe_truncate(formatted_output, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                    "metadata": {
                        "node_type": NodeType.OUTPUT.value,
                        "format": output_format,
                        "persist": persist,
                        "is_terminal": True,
                    },
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            # 출력 이벤트
            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(formatted_output, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                processor_name=node_name,
                node_id=node_id,
            )

            # 완료 이벤트
            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                execution_time_ms=0,  # Output은 즉시 완료
                node_id=node_id,
            )

            # output_update - 최종 결과
            yield build_output_update(
                formatted_output,
                metadata={
                    "node_name": node_name,
                    "format": output_format,
                    "is_terminal": True,
                },
            )

        except Exception as e:
            error_msg = f"Output node error: {str(e)}"
            logger.error("[OutputNode] %s: %s", node_id, error_msg)

            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
                node_id=node_id,
                error_type=type(e).__name__,
                processor_type=NodeType.OUTPUT.value,
            )
            yield build_output_update(f"Output 오류: {error_msg}")

    def _format_output(
        self,
        input_data: Any,
        output_format: str,
        template: str | None,
        fields: list,
    ) -> Any:
        """
        입력 데이터를 지정된 형식으로 변환

        Args:
            input_data: 원본 입력
            output_format: 출력 형식
            template: 출력 템플릿 (선택적)
            fields: 추출할 필드 목록 (선택적)

        Returns:
            변환된 출력
        """
        # 1. 템플릿 적용 (있는 경우)
        if template:
            try:
                result = template.replace("${input}", str(input_data))
                # 중첩 필드 치환 지원
                if isinstance(input_data, dict):
                    for key, value in input_data.items():
                        result = result.replace(f"${{{key}}}", str(value))
                return result
            except Exception as e:
                logger.warning("[OutputNode] Template application failed: %s", e)
                # 템플릿 실패 시 원본 반환

        # 2. 필드 추출 (있는 경우)
        if fields and isinstance(input_data, dict):
            extracted = {k: input_data.get(k) for k in fields if k in input_data}
            if len(extracted) == 1:
                # 단일 필드면 값만 반환
                return list(extracted.values())[0]
            input_data = extracted

        # 3. 포맷 변환
        if output_format == OutputFormat.PASSTHROUGH:
            return input_data

        elif output_format == OutputFormat.JSON:
            if isinstance(input_data, str):
                try:
                    return json.loads(input_data)
                except json.JSONDecodeError:
                    return {"text": input_data}
            return input_data

        elif output_format == OutputFormat.MARKDOWN:
            if isinstance(input_data, dict):
                lines = []
                for key, value in input_data.items():
                    lines.append(f"**{key}**: {value}")
                return "\n".join(lines)
            elif isinstance(input_data, list):
                return "\n".join(f"- {item}" for item in input_data)
            return str(input_data)

        elif output_format == OutputFormat.TEXT:
            if isinstance(input_data, dict):
                return json.dumps(input_data, ensure_ascii=False, indent=2)
            elif isinstance(input_data, list):
                # UCF content parts (e.g. an LLM node's [{"type": "text", "text": ...}])
                # are text, not Python reprs: str()/repr leaked into the terminal
                # output and broke the canonical-transcript completion gate.
                if any(isinstance(item, dict) and "type" in item for item in input_data):
                    text_parts: list[str] = []
                    for item in input_data:
                        if isinstance(item, str):
                            text_parts.append(item)
                        elif isinstance(item, dict) and str(item.get("type") or "").strip().lower() == "text":
                            text_parts.append(str(item.get("text") or ""))
                        elif isinstance(item, dict):
                            text_parts.append(json.dumps(item, ensure_ascii=False))
                        else:
                            text_parts.append(str(item))
                    return "\n".join(text_parts)
                return "\n".join(str(item) for item in input_data)
            return str(input_data)

        # 알 수 없는 형식은 passthrough
        logger.warning("[OutputNode] Unknown format '%s', using passthrough", output_format)
        return input_data
