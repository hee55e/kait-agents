# environments/base.py
"""Base interface for execution environments"""

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from typing import Any

logger = logging.getLogger(__name__)


class ExecutionEnvironment(ABC):
    """
    실행 환경 베이스 인터페이스

    프로세서 타입이 실행되는 환경을 정의
    격리 수준, 리소스 제한, 보안 정책 등을 관리
    """

    @abstractmethod
    async def setup(self) -> None:
        """환경 초기화"""
        pass

    @abstractmethod
    async def execute(
        self, processor_type: Any, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        프로세서 타입 실행

        Args:
            processor_type: 실행할 프로세서 타입 인스턴스
            input_data: 입력 데이터
            context: 실행 컨텍스트
            config: 프로세서 설정

        Returns:
            실행 결과
        """
        pass

    async def stream(
        self, processor_type: Any, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        스트리밍 실행

        기본 구현은 execute를 호출하고 결과를 yield
        """
        result = await self.execute(processor_type, input_data, context, config)
        yield result

    @abstractmethod
    async def cleanup(self) -> None:
        """환경 정리"""
        pass

    def get_capabilities(self) -> dict[str, bool]:
        """
        환경이 지원하는 기능

        Returns:
            지원 기능 딕셔너리
        """
        return {"file_system": False, "network": False, "code_execution": False, "gpu": False, "docker": False}

    def get_resource_limits(self) -> dict[str, Any]:
        """
        리소스 제한

        Returns:
            리소스 제한 설정
        """
        return {
            "memory_mb": None,  # None = 무제한
            "cpu_percent": None,
            "timeout_seconds": None,
            "max_file_size_mb": None,
        }

    def describe(self) -> dict[str, Any]:
        """환경 설명"""
        return {
            "type": self.__class__.__name__,
            "capabilities": self.get_capabilities(),
            "resource_limits": self.get_resource_limits(),
        }
