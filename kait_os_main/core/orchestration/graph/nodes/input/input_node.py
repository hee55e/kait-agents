"""
Input Node Executor - 사용자 입력 노드

그래프 실행 시 사용자 입력을 받는 노드입니다.
두 가지 모드로 동작:
1. default_value가 설정되면: 해당 값을 즉시 출력
2. prompt_at_runtime이 true이면: 실행 시 사용자 입력 대기 (HITL과 유사)

사용 사례:
- 그래프 시작 시 파라미터 입력
- 조건부 분기 전 사용자 선택
- 미리 정의된 기본값으로 빠른 실행
"""

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.interrupts import InterruptInfo

from ...events import event as evt
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from ...internal_events import build_interrupt_request, build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class InputNodeExecutor(NodeExecutor):
    """
    Input Node Executor

    config 구조:
    {
        "label": "파라미터 이름",
        "description": "입력 설명",
        "default_value": "기본값" | {"key": "value"},
        "prompt_at_runtime": false,  // true면 실행 시 입력 대기
        "prompt_message": "입력 요청 메시지",  // 런타임 입력 요청 시 표시할 메시지
        "input_type": "text" | "choice" | "number",  // 런타임 입력 타입
        "choices": ["옵션1", "옵션2"],  // choice 타입일 때
        "required": true,  // default가 없고 prompt_at_runtime이 false면 에러
    }
    """

    HANDLED_TYPES = {NodeType.INPUT}

    @staticmethod
    def _has_default_value(value: Any) -> bool:
        """Return whether default_value should override the original user prompt.

        The Studio form stores an untouched textarea as an empty string in some
        paths. That must mean "no default" for InputNode, otherwise a newly
        added input node swallows the user's prompt and outputs "".
        """
        if value is None:
            return False
        if isinstance(value, str):
            return value.strip() != ""
        return True

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """input 노드 타입 처리"""
        return resolve_node_type(node_data) == NodeType.INPUT

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        Input 노드 실행

        1. default_value가 있으면 즉시 그 값을 출력
        2. prompt_at_runtime이 true면 HITL처럼 사용자 입력 대기
        3. 둘 다 없으면 빈 값 또는 에러
        """
        start_time = time.perf_counter()
        node_name = self.resolve_node_name(node_data, f"Input_{node_id}")
        config = node_data.get("config") or {}

        # Expression 해석 컨텍스트
        resolver_context = self.build_resolver_context(ctx, step)

        # 설정 추출
        label = config.get("label", node_name)
        description = config.get("description", "")
        default_value = config.get("default_value")
        prompt_at_runtime = config.get("prompt_at_runtime", False)
        prompt_message = config.get("prompt_message")
        input_type = config.get("input_type", "text")
        choices = config.get("choices", [])
        required = config.get("required", False)

        # Expression 해석 (default_value가 표현식일 수 있음)
        if isinstance(default_value, str) and "${" in default_value:
            default_value = ExpressionResolver.resolve(default_value, resolver_context)
        has_default_value = self._has_default_value(default_value)

        logger.info(
            "[InputNode] Step %s: Input Node '%s' - default=%s, prompt_at_runtime=%s",
            step,
            node_id,
            has_default_value,
            prompt_at_runtime,
        )

        # 시작 이벤트
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=description or f"Input: {label}",
            is_terminal=False,
            node_id=node_id,
            processor_type="input",
            sequence=ctx.next_sequence(),
        )

        # Case 1: default_value가 있고 prompt_at_runtime이 false
        # ✅ FIX: 빈 문자열도 "무값"으로 처리 - 사용자 입력으로 fallback
        if has_default_value and not prompt_at_runtime:
            # 즉시 default_value 출력
            output_value = default_value

            # 노드 출력 저장
            await ctx.set_node_output(node_id, output_value)

            # 로그
            await ctx.add_log(
                {
                    "type": "input_default",
                    "node_name": node_name,
                    "value": self.safe_truncate(output_value, 200),
                    "step": step,
                    "is_user_message": False,
                }
            )

            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"input_{node_id}",
                    "step": step,
                    "input": ctx.current_input,
                    "output": self.safe_truncate(output_value, 500),
                    "metadata": {"node_type": "input", "source": "default"},
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            # processor_output 이벤트
            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(output_value, 500),
                processor_name=node_name,
                node_id=node_id,
            )

            # output_update
            # output_update
            yield build_output_update(output_value)

            # ✅ 완료 이벤트 (Infinite Loading 방지)
            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                node_id=node_id,
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
            )
            return

        # Case 2: prompt_at_runtime이 true - 사용자 입력 대기
        if prompt_at_runtime:
            prompt = (
                prompt_message.strip()
                if isinstance(prompt_message, str) and prompt_message.strip()
                else description or f"Please enter {label}:"
            )

            # awaiting_input 이벤트 전송
            yield evt.awaiting_input(
                node_id=node_id,
                node_name=node_name,
                prompt=prompt,
                input_type=input_type,
                choices=choices if input_type == "choice" else None,
                timeout_seconds=config.get("timeout_seconds", 300),
                pending_output=str(default_value) if has_default_value else None,
                step=step,
                session_id=ctx.session_id,
                continue_node_id=None,  # Input 노드는 다음 엣지로 자동 이동
                reject_node_id=None,
            )

            # 인터럽트 정보
            interrupt_info: InterruptInfo = {
                "interrupt_type": input_type,
                "message": prompt,
                "choices": choices,
                "timeout_seconds": config.get("timeout_seconds", 300),
                "continue_node_id": None,
                "reject_node_id": None,
                "pending_output": default_value if has_default_value else None,
                "node_id": node_id,
                "source_node_id": node_id,
                "step": step,
            }

            # 노드 출력 (대기 상태)
            await ctx.set_node_output(
                node_id,
                {
                    "status": "awaiting_input",
                    "input_type": input_type,
                    "prompt": prompt,
                    "default_value": default_value if has_default_value else None,
                },
            )

            await ctx.add_log(
                {
                    "type": "input_request",
                    "node_name": node_name,
                    "input_type": input_type,
                    "prompt": prompt,
                    "step": step,
                    "is_user_message": False,
                }
            )

            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"input_{node_id}",
                    "step": step,
                    "input": ctx.current_input,
                    "output": f"Awaiting user input ({input_type})",
                    "metadata": {"node_type": "input", "input_type": input_type},
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            yield evt.processor_output(
                step=step,
                output=f"[대기중] {prompt}",
                processor_name=node_name,
                node_id=node_id,
            )

            # 인터럽트 요청
            yield build_interrupt_request(interrupt_info)
            yield build_output_update(
                default_value or "",
                metadata={"interrupt_requested": True},
            )
            return

        # Case 3: default도 없고 prompt_at_runtime도 false
        # → 사용자의 원래 입력(initial_input)을 그대로 전달
        # 이렇게 하면 첨부파일, 음성, 멀티모달 등 모든 입력이 그대로 흐름
        if not has_default_value:
            # 사용자 원래 입력 사용 (세션 채팅과 동일한 동작)
            output_value = ctx.initial_input
            source = "user_input"
            logger.info("[InputNode] Step %s: Using user's original input (no default_value)", step)
        else:
            output_value = default_value
            source = "default"

        # required 체크: 입력이 반드시 필요한데 비어있으면 에러
        if required and not output_value:
            error_msg = f"Input '{label}' is required but no value provided"
            logger.error("[InputNode] %s: %s", node_id, error_msg)
            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
            )
            yield build_output_update(f"Input 오류: {error_msg}")
            return

        await ctx.set_node_output(node_id, output_value)

        await ctx.add_executed_processor(
            {
                "processor_name": node_name,
                "processor_id": f"input_{node_id}",
                "step": step,
                "input": ctx.current_input,
                "output": self.safe_truncate(output_value, 500)
                if isinstance(output_value, str)
                else str(output_value)[:500],
                "metadata": {"node_type": "input", "source": source},
                "config": self.build_config_for_finalizer(node_data),
            }
        )

        yield evt.processor_output(
            step=step,
            output=self.safe_truncate(output_value, 500) if isinstance(output_value, str) else str(output_value)[:500],
            processor_name=node_name,
            node_id=node_id,
        )

        yield build_output_update(output_value)

        # ✅ 완료 이벤트 (Infinite Loading 방지)
        yield evt.processor_complete(
            step=step,
            processor_name=node_name,
            node_id=node_id,
            execution_time_ms=(time.perf_counter() - start_time) * 1000,
        )
