# environments/standard.py
"""Standard execution environment - Default environment"""

import logging
from collections.abc import AsyncGenerator
from typing import Any

from .base import ExecutionEnvironment

logger = logging.getLogger(__name__)


class StandardEnvironment(ExecutionEnvironment):
    """
    표준 실행 환경

    일반적인 Python 프로세스에서 실행
    모든 기능에 접근 가능 (제한 없음)
    """

    async def setup(self) -> None:
        """환경 초기화 - 표준 환경은 특별한 설정 불필요"""
        logger.debug("Standard environment initialized")

    async def execute(
        self, processor_type: Any, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        표준 환경에서 프로세서 실행

        단순히 프로세서 타입의 execute를 호출
        """
        if not processor_type:
            return {"error": "No processor type provided", "type": "error"}

        try:
            # 프로세서 타입 직접 실행
            result = await processor_type.execute(input_data, context, config)
            return result

        except Exception as e:
            logger.error(f"Execution failed in standard environment: {e}")
            return {"error": str(e), "type": "execution_error"}

    async def stream(
        self, processor_type: Any, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        표준 환경에서 스트리밍 실행
        """
        if not processor_type:
            yield {"error": "No processor type provided", "type": "error"}
            return

        try:
            # 프로세서가 스트리밍 지원하는지 확인
            if hasattr(processor_type, "supports_streaming") and processor_type.supports_streaming():
                # 스트리밍 실행
                async for chunk in processor_type.stream(input_data, context, config):
                    yield chunk
            else:
                # 일반 실행 후 결과 반환
                result = await processor_type.execute(input_data, context, config)
                yield result

        except Exception as e:
            logger.error(f"Streaming failed in standard environment: {e}")
            yield {"error": str(e), "type": "execution_error"}

    async def cleanup(self) -> None:
        """환경 정리 - 표준 환경은 특별한 정리 불필요"""
        logger.debug("Standard environment cleanup completed")

    def get_capabilities(self) -> dict[str, bool]:
        """표준 환경은 모든 기능 지원"""
        return {
            "file_system": True,
            "network": True,
            "code_execution": True,
            "gpu": True,  # 시스템에 GPU가 있다면
            "docker": False,  # Docker는 별도 환경
        }

    def get_resource_limits(self) -> dict[str, Any]:
        """표준 환경은 리소스 제한 없음"""
        return {
            "memory_mb": None,
            "cpu_percent": None,
            "timeout_seconds": 600,  # 기본 10분
            "max_file_size_mb": 100,  # 기본 100MB
        }
