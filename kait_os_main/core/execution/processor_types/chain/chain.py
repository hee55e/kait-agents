# processor_types/chain.py
"""Workflow Chain Processor Type - Automatic multi-tool orchestration"""

import logging
import re
from collections.abc import AsyncGenerator
from typing import Any

from pydantic import ValidationError

from kait_os_main.schemas.node_configs import ChainProcessorConfig

from ..base import ProcessorType
from ..mixins.recursion import RecursionMixin

logger = logging.getLogger(__name__)
from kait_os_main.core.common.events import InternalEventType


class ChainProcessorType(ProcessorType, RecursionMixin):
    """
    워크플로우 체인 프로세서

    하나의 도구처럼 보이지만 내부에서 여러 UTCP 도구를 자동으로 순차 실행합니다.

    예시: 라이엇 전적 검색
    {
      "chain": [
        {
          "tool": "riot_get_summoner",
          "args": {"summoner_name": "{{input.summoner_name}}"},
          "output_mapping": {"puuid": "summoner_puuid"}
        },
        {
          "tool": "riot_get_match_history",
          "args": {"puuid": "{{step1.puuid}}", "count": 5},
          "output_mapping": {"match_ids": "matches"}
        },
        {
          "tool": "riot_get_match_detail",
          "args": {"match_id": "{{step2.match_ids[0]}}"},
          "loop": {"source": "step2.match_ids", "max": 5}
        }
      ]
    }
    """

    def __init__(self):
        super().__init__()
        self.tool_executor = None  # 런타임에 주입됨

    def get_required_config_keys(self) -> list[str]:
        """필수: chain (Pydantic 검증으로 대체됨)"""
        return ["chain"]

    def get_optional_config_keys(self) -> list[str]:
        """선택적 설정들"""
        return [
            "stop_on_error",  # 에러 시 중단 (기본: True)
            "parallel_steps",  # 병렬 실행 가능 스텝 (기본: [])
            "output_format",  # 최종 출력 포맷 (기본: "detailed")
            "timeout_per_step",  # 스텝별 타임아웃 (기본: 30초)
        ]

    async def _save_execution_log(self, log_entry: dict[str, Any], session_id: str):
        """실행 로그 저장"""
        # 실제 구현은 execution_logs 서비스 사용
        logger.info(f"Chain step executed: {log_entry.get('step', 'unknown')}")

    def _resolve_value(self, value: Any, step_results: list[dict], input_data: dict) -> Any:
        """
        {{variable}} 형식 변수 치환

        지원 형식:
        - {{input.field}}: 입력 데이터의 field
        - {{step1.field}}: 1번 스텝 결과의 field
        - {{step2.data[0]}}: 2번 스텝 결과 배열의 첫 항목
        """
        if not isinstance(value, str):
            return value

        # {{variable}} 패턴 찾기
        pattern = r"\{\{([^}]+)\}\}"
        matches = re.findall(pattern, value)

        if not matches:
            return value

        # 모든 변수 치환
        result = value
        for match in matches:
            replacement = self._get_nested_value(match, step_results, input_data)
            result = result.replace(f"{{{{{match}}}}}", str(replacement))

        return result

    def _get_nested_value(self, path: str, step_results: list[dict], input_data: dict) -> Any:
        """
        중첩 경로에서 값 추출

        예시:
        - "input.summoner_name" → input_data["summoner_name"]
        - "step1.puuid" → step_results[0]["output"]["puuid"]
        - "step2.match_ids[0]" → step_results[1]["output"]["match_ids"][0]
        """
        parts = path.split(".")

        # 루트 결정
        if parts[0] == "input":
            current = input_data
            parts = parts[1:]
        elif parts[0].startswith("step"):
            step_num = int(parts[0][4:]) - 1  # step1 → 0
            if step_num >= len(step_results):
                raise ValueError(f"Step {parts[0]} not executed yet")
            current = step_results[step_num].get("output", {})
            parts = parts[1:]
        else:
            raise ValueError(f"Unknown root: {parts[0]}")

        # 중첩 경로 탐색
        for part in parts:
            # 배열 인덱스 처리 [0]
            if "[" in part:
                key, index = part.split("[")
                index = int(index.rstrip("]"))
                if key:
                    current = current[key][index]
                else:
                    current = current[index]
            else:
                current = current[part]

        return current

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        워크플로우 체인 실행
        """
        try:
            chain_config = ChainProcessorConfig(**config)
        except ValidationError as e:
            logger.error(f"[Chain] Config validation failed: {e}")
            return {"error": f"Invalid config: {e}", "results": []}

        chain = chain_config.chain
        stop_on_error = chain_config.stop_on_error

        if not chain:
            return {"error": "No chain steps defined", "results": []}

        step_results = []

        tool_executor = self._get_tool_executor(context)

        for idx, step in enumerate(chain, 1):
            tool_name = step.tool
            tool_args_template = step.args
            output_mapping = step.output_mapping or {}
            loop_config = step.loop

            logger.info(f"[Chain] Step {idx}/{len(chain)}: {tool_name}")

            try:
                # 변수 치환
                resolved_args = {}
                for key, value in tool_args_template.items():
                    resolved_args[key] = self._resolve_value(value, step_results, input_data)

                # 루프 처리
                if loop_config:
                    loop_results = await self._execute_loop(
                        tool_name, resolved_args, tool_executor, loop_config, step_results, input_data, context
                    )
                    output = loop_results
                else:
                    # 단일 도구 실행
                    output = await self._execute_tool_step(
                        tool_executor,
                        tool_name=tool_name,
                        tool_args=resolved_args,
                        context=context,
                    )

                # 출력 매핑 적용
                if output_mapping:
                    mapped_output = {}
                    for source_key, target_key in output_mapping.items():
                        if source_key in output:
                            mapped_output[target_key] = output[source_key]
                    output = {**output, **mapped_output}

                step_result = {
                    "step": idx,
                    "tool": tool_name,
                    "tool_args": resolved_args,
                    "output": output,
                    "success": True,
                }

            except Exception as e:
                logger.error(f"[Chain] Step {idx} failed: {e}", exc_info=True)
                step_result = {
                    "step": idx,
                    "tool": tool_name,
                    "tool_args": tool_args_template,
                    "error": str(e),
                    "success": False,
                }

                if stop_on_error:
                    step_results.append(step_result)
                    break

            step_results.append(step_result)

        # 최종 결과 포맷팅
        return self._format_output(step_results, chain_config)

    async def _execute_loop(
        self,
        tool_name: str,
        base_args: dict[str, Any],
        tool_executor: Any,
        loop_config: dict[str, Any],
        step_results: list[dict],
        input_data: dict,
        context: dict[str, Any],
    ) -> list[Any]:
        """
        루프 실행

        loop_config:
        {
          "source": "step2.match_ids",  # 반복할 배열
          "max": 5,                      # 최대 반복 횟수
          "var": "item"                  # 루프 변수명
        }
        """
        source_path = loop_config.get("source", "")
        max_iterations = loop_config.get("max", 10)
        var_name = loop_config.get("var", "item")

        # 소스 배열 가져오기
        source_array = self._get_nested_value(source_path, step_results, input_data)

        if not isinstance(source_array, list):
            raise ValueError(f"Loop source must be array, got {type(source_array)}")

        results = []
        for i, item in enumerate(source_array[:max_iterations]):
            # 루프 변수 추가
            loop_args = {**base_args}

            # {{loop.item}} 치환
            for key, value in loop_args.items():
                if isinstance(value, str) and "{{loop." in value:
                    loop_args[key] = value.replace(f"{{{{loop.{var_name}}}}}", str(item))

            logger.info(f"[Chain Loop] Iteration {i + 1}/{len(source_array)}: {tool_name}")

            result = await self._execute_tool_step(
                tool_executor,
                tool_name=tool_name,
                tool_args=loop_args,
                context=context,
            )
            results.append(result)

        return results

    def _get_tool_executor(self, context: dict[str, Any]):
        if self.tool_executor is not None:
            return self.tool_executor

        from kait_os_main.core.execution.executor_config_access import (
            resolve_executor_authorization_document,
        )
        from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory

        return get_tool_executor_factory().create(
            db=context.get("db"),
            user=context.get("user"),
            session_id=context.get("session_id"),
            ai_instance_id=context.get("ai_instance_id"),
            unit_of_work=context.get("unit_of_work"),
            trusted_authorization_document=resolve_executor_authorization_document(
                context.get("executor_config")
            ),
        )

    async def _execute_tool_step(
        self,
        tool_executor: Any,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any],
    ) -> Any:
        result = await tool_executor.execute_tool_by_name(
            tool_name=tool_name,
            tool_args=tool_args,
            pipeline_state=context.get("pipeline_state"),
        )
        if result.get("status") != "success":
            raise RuntimeError(result.get("result", "Tool execution failed"))
        return result.get("result")

    def _format_output(self, step_results: list[dict], config: ChainProcessorConfig) -> dict[str, Any]:
        """최종 출력 포맷팅"""
        output_format = config.output_format

        if output_format == "compact":
            # 마지막 스텝 결과만 반환
            if step_results:
                return step_results[-1].get("output", {})
            return {}

        elif output_format == "summary":
            # 요약 정보만
            return {
                "total_steps": len(step_results),
                "successful_steps": sum(1 for s in step_results if s.get("success") is True),
                "final_output": step_results[-1].get("output") if step_results else None,
            }

        else:  # detailed (기본)
            # 모든 단계 정보 포함
            return {
                "chain_execution": {
                    "total_steps": len(step_results),
                    "successful": sum(1 for s in step_results if s.get("success") is True),
                    "failed": sum(1 for s in step_results if s.get("success") is False),
                    "steps": step_results,
                },
                "final_output": step_results[-1].get("output") if step_results else None,
                "type": "workflow_chain_result",
            }

    def supports_streaming(self) -> bool:
        """스트리밍 지원"""
        return True

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        """스트리밍 실행"""
        # 체인의 각 단계를 스트리밍으로 전송
        result = await self.execute(input_data, context, config)

        yield {
            "event": InternalEventType.RESULT.value,
            "data": {"output": result},
        }

    def describe(self) -> dict[str, Any]:
        """타입 설명"""
        return {
            **super().describe(),
            "description": "도구 체인 실행 타입 - RecursionMixin 활용",
            "features": ["순차적 도구 실행", "RecursionMixin으로 재귀 지원", "결과 체이닝", "에러 처리"],
        }
