# 파일명: core/orchestration/response_builder.py
# 파이프라인 응답 빌더 모듈

import logging
from typing import Any

logger = logging.getLogger(__name__)


class PipelineResponseBuilder:
    """
    파이프라인 실행 결과에서 최종 응답 생성
    """

    @staticmethod
    def build_final_response(execution_logs: list[dict[str, Any]], default_response: str = "") -> str:
        """
        최종 응답 생성 - [DEPRECATED] 텍스트 이중 소유권 방지를 위해 제공된 default_response만 반환.
        진짜 답변은 ChatMessage.content에서 소유함.
        """
        return default_response

    @staticmethod
    def extract_processor_outputs(
        execution_logs: list[dict[str, Any]], include_excluded: bool = False
    ) -> list[dict[str, Any]]:
        """
        실행 로그에서 프로세서 출력만 추출

        Args:
            execution_logs: 실행 로그 리스트
            include_excluded: exclude_from_final_context=True인 출력도 포함할지

        Returns:
            프로세서 출력 리스트
        """
        outputs = []

        for log in execution_logs:
            if log.get("type") == "processor_output":
                if not include_excluded and log.get("exclude_from_final_context", False):
                    continue

                outputs.append(
                    {
                        "processor_name": log.get("processor_name"),
                        "metadata": log.get("metadata", {}),
                        "excluded": log.get("exclude_from_final_context", False),
                    }
                )

        return outputs

    @staticmethod
    def combine_outputs(outputs: list[str], separator: str = "\n\n", dedup: bool = False) -> str:
        """
        여러 출력을 하나로 결합

        Args:
            outputs: 출력 문자열 리스트
            separator: 구분자
            dedup: 중복 제거 여부

        Returns:
            결합된 출력
        """
        if dedup:
            # 중복 제거 (순서 유지)
            seen = set()
            unique_outputs = []
            for output in outputs:
                if output not in seen:
                    seen.add(output)
                    unique_outputs.append(output)
            outputs = unique_outputs

        return separator.join(outputs) if outputs else ""

    @staticmethod
    def format_tool_logs(execution_logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        도구 실행 로그 포맷팅 - [DEPRECATED] 스냅샷 중복 방지를 위해 빈 리스트 반환.
        도구 결과는 canonical_turn_transcript 또는 개별 메시지 로우를 통해 관리됨.
        """
        return []
