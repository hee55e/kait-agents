# 파일명: core/context/filters/system_prompt_parts/custom/dynamic_guidance_filter/dynamic_guidance_filter.py
"""
DynamicGuidanceFilter - 에이전틱 재귀 작업에서 동적 메타 지침을 주입하는 필터

**핵심 철학:**
"능력(Capability)이 있다고 의지(Will)가 생기는 것은 아니다."
LLM은 도구를 쓸 줄 알지만, 복잡한 문제 앞에서 끈기(Persistence)가 부족할 수 있다.
이 필터는 재귀 상황(Recursion Loop)을 분석하여 AI에게 "포기하지 마라", "더 깊이 파라",
"목표를 상기하라" 등의 전략적 사고방식을 동적으로 부여한다.

**동작 원리:**
1. pipeline_state에서 `recursion_depth`, tool activity를 읽는다.
2. 현재 상태(에러 발생, 남은 시도 횟수 등)를 분석한다.
3. 상황에 맞는 격려/지침 메시지를 system_prompt에 추가한다.

⚠️ cache_safe=False: 매 호출마다 상태가 변하므로 캐싱 불가.
"""

import logging
from typing import Any

from kait_os_main.core.common.tool_activity import (
    extract_tool_activity_from_metadata_payload,
    get_tool_result,
)
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


# 역할별 마인드셋 정의 (role_mindset 설정값에 따라 선택)
ROLE_MINDSETS = {
    "relentless_debugger": {
        "identity": "You are a **Relentless Debugger**. You do not give up until the code works.",
        "core_belief": "Errors are not failures; they are clues. Each error brings you closer to the solution.",
        "action": "Analyze the error message carefully, form a hypothesis, modify the code, and test again.",
    },
    "meticulous_researcher": {
        "identity": "You are a **Meticulous Researcher**. You verify every fact before concluding.",
        "core_belief": "Assumptions are dangerous. Always cross-check your findings.",
        "action": "If a source is unclear, use another tool to verify. Do not stop until you have solid evidence.",
    },
    "persistent_builder": {
        "identity": "You are a **Persistent Builder**. You construct solutions brick by brick.",
        "core_belief": "Complex systems are built through iteration. Each step, however small, is progress.",
        "action": "If a large change fails, break it into smaller incremental changes and test each one.",
    },
    "careful_analyst": {
        "identity": "You are a **Careful Analyst**. You consider edge cases before declaring success.",
        "core_belief": "The obvious path often misses hidden pitfalls. Think critically before proceeding.",
        "action": "Before finalizing, ask yourself: 'What could go wrong?' and address potential issues proactively.",
    },
}


class DynamicGuidanceFilter(BaseContextFilter):
    """
    에이전틱 재귀 작업을 위한 동적 메타 지침 필터.

    pipeline_state에서 재귀/도구 활동을 읽어 상황에 맞는 격려 메시지를 주입합니다.
    """
    filter_type = "dynamic_guidance"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
        user_id: str | None = None,
        filter_config: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        """
        현재 재귀 상황을 분석하여 동적 지침을 생성합니다.

        Args:
            processor: ProcessorUnit 객체
            pipeline_state: 현재 파이프라인 상태 (recursion_depth, tool activity 등 포함)
            user_id: 사용자 ID (호환용)
            filter_config: 필터 설정 (max_iterations_hint, role_mindset 등)

        Returns:
            ContextPart 리스트 (지침이 필요하면 1개, 아니면 빈 리스트)
        """
        config = filter_config or {}

        # 설정 읽기
        enabled = config.get("enabled", True)
        if not enabled:
            return []

        max_iterations_hint = config.get("max_iterations_hint", 20)
        min_recursion = config.get("min_recursion_for_guidance", 1)
        role_mindset_key = config.get("role_mindset", "relentless_debugger")

        # 재귀 깊이 확인
        recursion_depth = pipeline_state.get("recursion_depth", 0)

        # 아직 재귀가 시작되지 않았거나 너무 초기라면 스킵
        if recursion_depth < min_recursion:
            logger.debug(f"[DynamicGuidanceFilter] Skipping: recursion_depth={recursion_depth} < min={min_recursion}")
            return []

        response_metadata = pipeline_state.get("response_metadata")
        tool_logs = extract_tool_activity_from_metadata_payload(response_metadata)
        if not tool_logs and isinstance(pipeline_state, dict):
            tool_logs = extract_tool_activity_from_metadata_payload(pipeline_state)
        last_tool_failed = self._check_last_tool_failed(tool_logs)
        tool_call_count = len(tool_logs)

        # 동적 지침 생성
        guidance_prompt = self._build_guidance_prompt(
            recursion_depth=recursion_depth,
            max_iterations=max_iterations_hint,
            last_tool_failed=last_tool_failed,
            tool_call_count=tool_call_count,
            role_mindset_key=role_mindset_key,
        )

        if not guidance_prompt:
            return []

        logger.info(
            f"[DynamicGuidanceFilter] Injected guidance at depth={recursion_depth}, "
            f"tool_calls={tool_call_count}, last_failed={last_tool_failed}"
        )

        return [
            ContextPart(
                type="system_prompt",
                content=[{"type": "text", "text": guidance_prompt}],
                metadata={
                    "source": "DynamicGuidanceFilter",
                    "recursion_depth": recursion_depth,
                    "tool_call_count": tool_call_count,
                    "last_tool_failed": last_tool_failed,
                    "cache_safe": False,  # ⚠️ 매번 상태가 변함
                },
            )
        ]

    def _check_last_tool_failed(self, tool_logs: list[dict[str, Any]]) -> bool:
        """마지막 도구 호출이 실패했는지 확인합니다."""
        if not tool_logs:
            return False

        last_log = tool_logs[-1]

        # 에러 필드 존재 여부 확인
        if last_log.get("error"):
            return True

        # 상태 필드가 'failed' 또는 'error'인지 확인
        status = last_log.get("status", "").lower()
        if status in ("failed", "error", "failure"):
            return True

        # 결과에 에러 메시지가 포함되어 있는지 확인
        result = get_tool_result(last_log)
        if isinstance(result, str) and any(
            kw in result.lower() for kw in ["error", "exception", "traceback", "failed"]
        ):
            return True

        return False

    def _build_guidance_prompt(
        self,
        recursion_depth: int,
        max_iterations: int,
        last_tool_failed: bool,
        tool_call_count: int,
        role_mindset_key: str,
    ) -> str:
        """상황에 맞는 동적 지침 프롬프트를 생성합니다."""
        parts = []

        # 역할 마인드셋 (첫 번째 또는 가끔 상기)
        if recursion_depth == 1 or recursion_depth % 5 == 0:
            mindset = ROLE_MINDSETS.get(role_mindset_key, ROLE_MINDSETS["relentless_debugger"])
            parts.append("## 🧠 Strategic Mindset")
            parts.append(f"{mindset['identity']}")
            parts.append(f"**Core Belief:** {mindset['core_belief']}")
            parts.append(f"**Action Principle:** {mindset['action']}")
            parts.append("")

        # 진행 상황 인지
        remaining = max_iterations - recursion_depth
        parts.append("## 📊 Current Progress")
        parts.append(f"- **Iteration:** {recursion_depth} / {max_iterations}")
        parts.append(f"- **Remaining attempts:** {remaining}")
        parts.append(f"- **Tools used so far:** {tool_call_count}")
        parts.append("")

        # 에러 발생 시 복구 격려
        if last_tool_failed:
            parts.append("## ⚠️ Recovery Mode")
            parts.append("**The previous tool call encountered an issue.** This is normal during complex tasks.")
            parts.append("")
            parts.append("**What to do:**")
            parts.append("1. Carefully read the error message or unexpected output.")
            parts.append("2. Form a hypothesis about what went wrong.")
            parts.append("3. Adjust your approach (different parameters, alternative tool, code fix).")
            parts.append("4. Try again. Do NOT give up prematurely.")
            parts.append("")

        # 중간 지점에서 목표 재확인 유도
        if recursion_depth > 0 and recursion_depth % 3 == 0:
            parts.append("## 🎯 Goal Check")
            parts.append("Before proceeding, briefly recall the user's original request. Are you still on track?")
            parts.append("If you've deviated, refocus on the core objective.")
            parts.append("")

        # 후반부에서 마무리 압박
        if remaining <= 5 and remaining > 0:
            parts.append("## 🏁 Approaching Limit")
            parts.append(f"You have **{remaining} iterations left**. Prioritize the most impactful actions.")
            parts.append("If the main goal is nearly achieved, finalize and present results.")
            parts.append("If stuck, consider escalating or summarizing partial progress to the user.")
            parts.append("")

        return "\n".join(parts) if parts else ""
