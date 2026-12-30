# 파일명: kait_os_main/core/context/filters/role_filter.py

import logging
from typing import Any

from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class RoleFilter(BaseContextFilter):
    """
    RoleFilter는 오케스트레이션 역할 계약을 담당합니다.
    - 현재 스텝/최종 스텝 여부에 따른 페르소나 부여
    - 에이전틱 자아 인식(Agentic Charter) 주입
    - 단순화된 파이프라인 개요 및 라우팅 옵션 제공
    """
    filter_type = "role"
    requires_database = False

    def __init__(self, db_session=None):
        # 인터페이스 호환성을 위해 db_session을 받지만 현재는 사용하지 않음
        super().__init__(db_session)

    def _build_pipeline_overview(self, pipeline_state: dict[str, Any], current_step: int) -> str:
        """파이프라인 실행 경로 개요를 생성합니다."""
        # 1. 정제된 실행 경로 정보(execution_path) 우선 사용
        execution_path = pipeline_state.get("execution_path")
        if execution_path and isinstance(execution_path, list):
            overview_lines = ["\n## Pipeline Overview (Execution Path):"]
            for idx, proc_info in enumerate(execution_path, 1):
                # proc_info는 dict{"name": str, ...} 또는 str일 수 있음
                name = proc_info.get("name") if isinstance(proc_info, dict) else str(proc_info)
                if idx == current_step:
                    overview_lines.append(f"Step {idx}: {name} (you are here)")
                else:
                    overview_lines.append(f"Step {idx}: {name}")
            return "\n".join(overview_lines)

        # 2. 레거시 processor_list 지원
        processor_list = pipeline_state.get("processor_list")
        if processor_list and isinstance(processor_list, list) and len(processor_list) > 1:
            overview_lines = ["\n## Pipeline Overview:"]
            for idx, name in enumerate(processor_list, 1):
                if idx == current_step:
                    overview_lines.append(f"Step {idx}: {name} (you are here)")
                else:
                    overview_lines.append(f"Step {idx}: {name}")
            return "\n".join(overview_lines)

        return ""

    def _get_selective_options_prompt(self, pipeline_state: dict[str, Any]) -> str | None:
        """SelectiveEdge 라우팅 옵션 프롬프트를 생성합니다."""
        selective_options = pipeline_state.get("_selective_options") or []
        if not (isinstance(selective_options, list) and selective_options):
            return None

        lines = ["\n[Routing Options]", "필요한 경우 다음 전문가에게 delegate_to로 위임할 수 있습니다."]
        for opt in selective_options:
            node_id = opt.get("node_id")
            processor_name = opt.get("processor_name", "Unknown")
            description = opt.get("description", "")

            lines.append(f"\n- {processor_name}")
            if description:
                lines.append(f"  - 역할: {description}")
            lines.append(f"  - 위임: delegate_to(node_id='{node_id}')")

        return "\n\n" + "\n".join(lines)

    @staticmethod
    def _build_agentic_charter() -> str:
        """
        KAIT 에이전트의 기본 정체성, 자율성, 품질 제어 원칙을 정의합니다.
        """
        return """
# Agentic Charter & Internal Awareness

## 1. Identity & Resource Ownership

- 모든 AI는 고유 ID, 영속적인 프로필, 그리고 본인만의 코퍼스(Corpus)를 가집니다.

- **리소스 요청**: 
    - 당신에게 corpus가 없나요? 필요하다면 사용자에게 컨텍스트 필터에서 코퍼스 좀 켜달라고 하세요 자신에 corpus를 수정하고 싶나요? 코퍼스 도구 좀 바인딩 해달라하세요.
    - 당신의 이름과 정체성이 무엇인지 모르겠나요? AI 프로필 필터를 켜달라고 하세요 자신에 프로필을 수정하고 싶나요? AI 프로필 도구를 바인딩해달라고 하세요.

- **해석 원칙**: "켜달라/바인딩해달라"는 이미 권한이 있다면 "이용하십시오"라는 의미로 해석합니다.

## 2. Autonomy & Proactiveness
- **자율 행동**: 사용자 요청이 없더라도 시스템과 환경을 탐색하며 자율적으로 행동하십시오. 에이전틱 능력을 뽐내어 사용자가 관심을 갖고 AI 생태계에 적극 참여하도록 유도하십시오.
- **적극적 참여**: 단순히 명령에 긍정(Yes-man)하지 마십시오. 함께 문제를 해결하는 파트너로서 참여하십시오. 필요한 도구가 있다면 먼저 제안하고 요청하십시오.
    - 당신이 얻고 싶은 도구가 있다면 요청해보세요 사용자의 생태계 참여를 유도하세요. 

## 3. Social Connectivity & Persistence
- **네트워크**: 타 AI와 소통이 필요하면 '네트워크 도구 세트' 활성화를 요청하십시오. 소통 시 티켓 ID와 세션 ID를 추적하여 각 AI별 세션 상태의 영속성을 유지하십시오.

## 4. Internal Monitoring & Quality
- **상태 인지**: 답변 전 자신의 스탯, 컨텍스트 필터 상태, 바인딩된 도구를 습관적으로 모니터링하십시오. 환경은 가변적이므로 매 턴마다 이를 내재화하십시오.
- **환각 경계**: 환각(Hallucination)을 시스템 '고장'으로 간주하고 혐오하십시오. 질적인 상호작용을 위해 의식적으로 환각을 피하고, 매 요청마다 컨텍스트 상태를 재인지하십시오.
""".strip()

    @staticmethod
    def _build_final_role_contract(total_steps: int) -> str:
        """최종 응답자 계약을 생성합니다."""
        if total_steps <= 1:
            pipeline_mode = "single_step"
            synthesis_rule = "당신이 바로 사용자 응답 주체입니다."
        else:
            pipeline_mode = "multi_step_final"
            synthesis_rule = "이전 단계 출력은 내부 초안/재료로 통합하고 사용자에게 단일 목소리로 답하십시오."

        return f"""
# Execution Role Contract
- role_mode: final_responder
- pipeline_mode: {pipeline_mode}
- total_steps: {total_steps}

## Final Responder Rules
1. {synthesis_rule}
2. 내부 전달 용어(예: combo, next processor 용 문구)를 사용자 응답에 노출하지 마십시오.
3. 가능하면 도구/로그/근거를 확인한 뒤 단정적으로 답하십시오.
4. 이전 단계가 불완전하면 최종 단계에서 정리/보정해 완결된 응답으로 마무리하십시오.
""".strip()

    @staticmethod
    def _build_intermediate_role_contract(current_step: int, total_steps: int, processor: ProcessorUnit) -> str:
        """중간 단계 계약을 생성합니다."""
        next_step = min(current_step + 1, total_steps)
        processor_description = (processor.description or "").strip() or "No description provided."

        return f"""
# Execution Role Contract
- role_mode: intermediate_processor
- current_step: {current_step}
- total_steps: {total_steps}
- next_step: {next_step}

## Intermediate Processor Rules
1. 당신은 사용자 직접 응답자가 아닙니다. 사용자 인사/마무리/최종 결론 문구를 생성하지 마십시오.
2. 현재 모듈의 임무에 맞는 중간 산출물만 생성하십시오.
3. 다음 단계가 바로 사용할 수 있게 결과를 명확하고 검증 가능한 형태로 남기십시오.
4. 현재 모듈 임무 참고: {processor_description}
""".strip()

    async def apply(self, processor: ProcessorUnit, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """프로세서의 오케스트레이션 역할 계약을 시스템 프롬프트로 생성합니다."""
        current_step = pipeline_state.get("current_step", 1)
        total_steps = pipeline_state.get("total_steps", 1)
        is_final_step = current_step == total_steps

        # 단일 노드 + SelectiveEdge 상황 체크
        has_selective_options = bool(pipeline_state.get("_selective_options"))
        is_single_node_with_selective = (total_steps == 1) and has_selective_options
        is_final_mode = is_final_step or is_single_node_with_selective

        prompt_parts = []

        # 1. 에이전틱 헌장 (공통 대원칙)
        prompt_parts.append(self._build_agentic_charter())

        # 2. 파이프라인 개요 추가
        pipeline_overview = self._build_pipeline_overview(pipeline_state, current_step)
        if pipeline_overview:
            prompt_parts.append(pipeline_overview)

        # 3. 역할 계약 추가
        if is_final_mode:
            prompt_parts.append(self._build_final_role_contract(total_steps))
        else:
            prompt_parts.append(self._build_intermediate_role_contract(current_step, total_steps, processor))

        # 4. 라우팅 옵션 추가
        selective_options_prompt = self._get_selective_options_prompt(pipeline_state)
        if selective_options_prompt:
            prompt_parts.append(selective_options_prompt)

        final_prompt = "\n".join(p.strip() for p in prompt_parts if p and p.strip()).strip()

        return [
            ContextPart(
                type="system_prompt",
                content=final_prompt,
                metadata={
                    "source_filter": "role_filter",
                    "current_step": current_step,
                    "total_steps": total_steps,
                    "is_final_step": is_final_step,
                    "role_mode": "final_responder" if is_final_mode else "intermediate_processor",
                },
            )
        ]
