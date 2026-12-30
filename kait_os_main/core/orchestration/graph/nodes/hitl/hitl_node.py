"""
Human-In-The-Loop (HITL) Node Executor - 사용자 승인/입력 대기 노드

파이프라인 실행 중 사용자의 승인이나 입력이 필요한 지점에서
실행을 일시 중단하고, 사용자 응답 후 재개합니다.

사용 사례:
- 민감한 작업 전 사용자 승인 요청
- 중간 결과 검토 및 수정 허용
- 사용자 입력이 필요한 대화형 워크플로우
"""

import json
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.interrupts import InterruptInfo

from ...events import event as evt
from ...execution.context_keys import HITL_RESUME_KEY_PREFIX
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from ...internal_events import build_interrupt_request, build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor
from ..validation import build_config_error_events, format_validation_errors

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def _validate_hitl_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """
    HITL 노드 config를 검증합니다.

    Returns:
        (validated_config, error_message)
        성공 시: (validated_config_dict, None)
        실패 시: (None, error_message)
    """
    from kait_os_main.schemas.node_configs import HITLNodeConfig

    try:
        validated = HITLNodeConfig(**config)
        return validated.model_dump(), None

    except ValidationError as e:
        return None, f"HITL 노드 설정 오류: {format_validation_errors(e)}"
    except Exception as e:
        return None, f"HITL 노드 검증 중 오류: {str(e)}"


class HITLNodeExecutor(NodeExecutor):
    """
    Human-In-The-Loop Node Executor

    실행 흐름:
    1. HITL 노드가 내부 interrupt intent와 표시 데이터를 구성
    2. GraphExecutor가 checkpoint + DTT journal을 단일 커밋으로 확정
    3. committed receipt가 있는 interrupt_requested만 외부로 노출
    4. 클라이언트가 resume_execution API 호출 시 재개

    config 구조:
    {
        "prompt": "계속 진행하시겠습니까?",
        "input_type": "approval" | "text" | "choice",
        "choices": ["옵션1", "옵션2"],  # choice 타입일 때
        "timeout_seconds": 60,  # 선택값. 미지정 시 무제한 대기
        "continue_node_id": "next_node",
        "reject_node_id": "error_handler"
    }
    """

    HANDLED_TYPES = {NodeType.HITL}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """hitl_node 타입 처리"""
        return resolve_node_type(node_data) == NodeType.HITL

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        HITL 노드 실행

        이 노드는 실제로 "실행"하지 않고, 인터럽트 신호를 발생시켜
        GraphExecutor가 실행을 중단하도록 합니다.
        """
        node_name = self.resolve_node_name(node_data, f"HITL_{node_id}")
        raw_config = node_data.get("config", {})

        # ✅ Config 검증 (Pydantic)
        validated_config, validation_error = _validate_hitl_node_config(raw_config)

        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[HITLNode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        try:
            # Expression 해석 컨텍스트
            resolver_context = self.build_resolver_context(ctx, step)

            # 검증된 설정에서 값 추출
            prompt = validated_config.get("prompt", "계속 진행하시겠습니까?")
            if isinstance(prompt, str) and "${" in prompt:
                prompt = ExpressionResolver.resolve(prompt, resolver_context)

            input_type = validated_config.get("input_type", "approval")
            choices = validated_config.get("choices", [])
            timeout_seconds = validated_config.get("timeout_seconds")
            continue_node_id = validated_config.get("continue_node_id")
            reject_node_id = validated_config.get("reject_node_id")
        except Exception as e:
            error_msg = f"HITL config error: {str(e)}"
            logger.error("[HITLNode] %s: %s", node_id, error_msg)
            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
            )
            yield build_output_update(f"HITL 오류: {error_msg}")
            return

        # ✅ Check for Resume Flag (prevent loop) - PROPER IDEMPOTENCY FIX
        # Use get() instead of pop() so that if this node fails and retries, the flag is still there.
        resume_info = ctx.get_cache(f"{HITL_RESUME_KEY_PREFIX}{node_id}")
        if resume_info:
            decision = resume_info.get("decision", "approve")
            modified_input = resume_info.get("modified_input")

            logger.info(f"[HITLNode] Resuming node '{node_id}' with decision='{decision}'")

            # Start event (required for UI)
            yield evt.processor_start(
                step=step,
                name=node_name,
                description=f"Resumed ({decision})",
                is_terminal=False,
                node_id=node_id,
                processor_type="hitl",
                sequence=ctx.next_sequence(),
            )

            # Apply modification if any
            if modified_input is not None:
                ctx.update_current_input(modified_input)
                yield build_output_update(modified_input)

            await ctx.set_node_output(
                node_id,
                {
                    "status": "resumed",
                    "decision": decision,
                    "modified": modified_input is not None,
                },
            )

            # Output event
            yield evt.processor_output(
                step=step,
                output=f"User decision: {decision}",
                processor_name=node_name,
                node_id=node_id,
            )

            # Mark as completed
            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"hitl_{node_id}",
                    "step": step,
                    "output": f"Resumed: {decision}",
                    "metadata": {"decision": decision},
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                execution_time_ms=0.0,
                node_id=node_id,
            )

            # ✅ Cleanup: Now that we succeeded, remove the flag to prevent affecting future cyclic visits
            ctx.delete_cache(f"{HITL_RESUME_KEY_PREFIX}{node_id}")
            return

        logger.info("[HITLNode] Step %s: HITL Node '%s' - Requesting user input (type=%s)", step, node_id, input_type)

        # 시작 이벤트
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"Human Input Required: {prompt[:50]}...",
            is_terminal=False,  # HITL은 터미널이 아님
            node_id=node_id,
            processor_type="hitl",
            sequence=ctx.next_sequence(),
        )

        # 현재 출력 (pending output)
        pending_output = ctx.current_input
        if isinstance(pending_output, str) and len(pending_output) > 500:
            pending_output_preview = pending_output[:500] + "..."
        elif isinstance(pending_output, (dict, list)):
            preview_str = json.dumps(pending_output, ensure_ascii=False)
            pending_output_preview = preview_str[:500] + "..." if len(preview_str) > 500 else preview_str
        else:
            pending_output_preview = str(pending_output)[:500]

        # 인터럽트 정보를 컨텍스트에 저장
        # GraphExecutor가 INTERRUPT_SIGNAL을 받으면 이 정보를 사용하여 체크포인트 저장
        interrupt_info: InterruptInfo = {
            "interrupt_type": input_type,
            "message": prompt,
            "choices": choices,
            "timeout_seconds": timeout_seconds,
            "continue_node_id": continue_node_id,
            "reject_node_id": reject_node_id,
            "pending_output": pending_output,
            "node_id": node_id,
            "source_node_id": node_id,
            "step": step,
            "node_name": node_name,
            "pending_output_preview": pending_output_preview,
        }

        # 노드 출력 저장 (다음 노드에서 사용, ✅ _node_outputs는 ExecutionInitializer에서 초기화됨)
        await ctx.set_node_output(
            node_id,
            {
                "status": "awaiting_input",
                "input_type": input_type,
                "prompt": prompt,
            },
        )

        # 로그 기록
        hitl_log = {
            "type": "hitl_input",
            "node_name": node_name,
            "input_type": input_type,
            "prompt": prompt,
            "step": step,
            "total_steps": ctx.total_steps,
            "is_user_message": False,
        }
        await ctx.add_log(hitl_log)

        await ctx.add_executed_processor(
            {
                "processor_name": node_name,
                "processor_id": f"hitl_{node_id}",
                "step": step,
                "output": f"Awaiting user input ({input_type})",
                "metadata": {
                    "node_type": "hitl",
                    "input_type": input_type,
                    "prompt": prompt,
                },
                "config": self.build_config_for_finalizer(node_data),
            }
        )

        # 내부 신호: 인터럽트 요청
        # GraphExecutor가 이 신호를 받으면 INTERRUPT_SIGNAL을 next_node로 설정
        yield build_interrupt_request(interrupt_info)

        # output_update도 전송 (현재 입력 유지)
        yield build_output_update(
            ctx.current_input,
            metadata={
                "interrupt_requested": True,
                "continue_node_id": continue_node_id,
                "reject_node_id": reject_node_id,
            },
        )


class HITLResumeHandler:
    """
    HITL 재개 처리 유틸리티

    resume_execution API에서 사용자 응답을 처리할 때 사용합니다.
    """

    @staticmethod
    def process_user_response(
        interrupt_info: InterruptInfo,
        user_response: dict[str, Any],
    ) -> dict[str, Any]:
        """
        사용자 응답 처리

        Args:
            interrupt_info: 저장된 인터럽트 정보
            user_response: 사용자 응답
                {
                    "decision": "approve" | "reject" | "modify",
                    "input": "사용자 입력 (text 타입인 경우)",
                    "choice": "선택된 옵션 (choice 타입인 경우)",
                    "modified_output": "수정된 출력 (modify인 경우)"
                }

        Returns:
            처리 결과:
            {
                "next_node_id": "다음 노드 ID",
                "modified_input": "수정된 입력 (있는 경우)",
                "user_input": "사용자 입력",
            }
        """
        decision = user_response.get("decision", "approve")
        input_type = interrupt_info.get("interrupt_type", "approval")

        result = {
            "decision": decision,
            "user_input": None,
            "modified_input": None,
            "next_node_id": None,
        }

        if decision == "reject":
            result["next_node_id"] = interrupt_info.get("reject_node_id")
        else:
            result["next_node_id"] = interrupt_info.get("continue_node_id")

        # 입력 타입별 처리
        if input_type == "text":
            result["user_input"] = user_response.get("input", "")
        elif input_type == "choice":
            result["user_input"] = user_response.get("choice")
        elif input_type == "approval":
            result["user_input"] = decision

        # 수정된 출력 처리
        if decision == "modify" and "modified_output" in user_response:
            result["modified_input"] = user_response["modified_output"]

        return result
