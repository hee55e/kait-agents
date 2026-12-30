# processor_types/base.py
"""
Base interface for all processor types - DB independent

DSL 준비: 이 모듈은 ProcessorType 인터페이스의 타입 계약을 정의합니다.
processor_configs.py의 Pydantic 모델과 함께 사용하여 타입 안전성을 보장합니다.

Migration Path (Dict → Pydantic):
1. 현재: Dict[str, Any] 기반 (하위 호환)
2. 전환: Union[Model, Dict] 사용 (점진적)
3. 목표: Pydantic 모델 전용 (DSL 완료 시)
"""

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, Union

# Type imports for DSL readiness
if TYPE_CHECKING:
    from kait_os_main.core.execution.processor_configs import (
        BaseProcessorConfig,
        ProcessorInputData,
        ProcessorResultData,
        ProcessorRuntimeContext,
    )

logger = logging.getLogger(__name__)

# ============================================================================
# Type Aliases for Gradual Migration
# ============================================================================
# These allow both dict and Pydantic models during transition period
# After DSL migration: replace with pure Pydantic types

ProcessorInputType = Union["ProcessorInputData", dict[str, Any]]
ProcessorContextType = Union["ProcessorRuntimeContext", dict[str, Any]]
ProcessorResultType = Union["ProcessorResultData", dict[str, Any]]
ProcessorConfigType = Union["BaseProcessorConfig", dict[str, Any]]


class ProcessorType(ABC):
    """
    모든 프로세서 타입의 베이스 인터페이스

    핵심 원칙:
    1. DB 독립성 - 모든 타입은 DB 접근 없이 동작
    2. 순수 함수 - 입력을 받아 출력을 반환하는 순수 로직
    3. 상태는 Context - 모든 상태는 ExecutionContext가 관리

    DSL 준비:
    - 타입 시그니처는 Union[Pydantic, Dict]으로 점진적 마이그레이션 지원
    - ensure_* 헬퍼 메서드로 타입 안전 접근 제공
    - 구현체는 _typed_execute/_typed_stream 오버라이드로 강타입 사용 가능
    """

    def __init__(self):
        self.default_config: dict[str, Any] = {}

    # ========================================================================
    # Core Interface (Dict-based, backward compatible)
    # ========================================================================

    @abstractmethod
    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        동기 실행 모드

        Args:
            input_data: 입력 데이터 (이전 프로세서의 출력)
            context: 실행 컨텍스트 (메시지 히스토리, 세션 정보 등)
            config: 프로세서 설정 (모델, 파라미터 등)

        Returns:
            Dict[str, Any]: 처리 결과

        DSL Note:
            향후 ProcessorInputData, ProcessorRuntimeContext,
            ProcessorResultData 타입으로 마이그레이션 예정
        """
        pass

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        스트리밍 실행 모드

        기본 구현은 execute를 호출하고 결과를 yield
        스트리밍을 지원하는 타입은 이를 오버라이드
        """
        result = await self.execute(input_data, context, config)
        yield result

    # ========================================================================
    # Type-Safe Helpers (for gradual migration)
    # ========================================================================

    @staticmethod
    def ensure_input(data: ProcessorInputType) -> "ProcessorInputData":
        """
        Dict를 ProcessorInputData로 변환 (타입 안전 접근용)

        Usage:
            typed_input = self.ensure_input(input_data)
            text = typed_input.get_text()
        """
        from kait_os_main.core.execution.processor_configs import ensure_processor_input

        return ensure_processor_input(data)

    @staticmethod
    def ensure_context(data: ProcessorContextType) -> "ProcessorRuntimeContext":
        """
        Dict를 ProcessorRuntimeContext로 변환 (타입 안전 접근용)

        Usage:
            typed_ctx = self.ensure_context(context)
            session_id = typed_ctx.session_id
        """
        from kait_os_main.core.execution.processor_configs import ensure_processor_context

        return ensure_processor_context(data)

    @staticmethod
    def ensure_result(data: ProcessorResultType) -> "ProcessorResultData":
        """
        Dict를 ProcessorResultData로 변환 (타입 안전 접근용)

        Usage:
            typed_result = self.ensure_result(result)
            if typed_result.is_success():
                output = typed_result.output
        """
        from kait_os_main.core.execution.processor_configs import ensure_processor_result

        return ensure_processor_result(data)

    @staticmethod
    def success_result(output: Any, metadata: dict | None = None) -> dict[str, Any]:
        """
        성공 결과 생성 헬퍼 (표준화된 출력 형식)

        Usage:
            return self.success_result(output="Hello", metadata={...})
        """
        from kait_os_main.core.execution.processor_configs import ProcessorResultData

        return ProcessorResultData.success(output, metadata).to_dict()

    @staticmethod
    def error_result(message: str, error_type: str = "ProcessorError") -> dict[str, Any]:
        """
        에러 결과 생성 헬퍼 (표준화된 출력 형식)

        Usage:
            return self.error_result("Something went wrong")
        """
        from kait_os_main.core.execution.processor_configs import ProcessorResultData

        return ProcessorResultData.failure(message, error_type).to_dict()

    # ========================================================================
    # Capability Inspection
    # ========================================================================

    def supports_streaming(self) -> bool:
        """스트리밍 지원 여부"""
        return False

    def validate_config(self, config: dict[str, Any]) -> bool:
        """
        설정 검증

        Args:
            config: 검증할 설정

        Returns:
            bool: 유효한 설정인지 여부
        """
        required = self.get_required_config_keys()
        return all(key in config for key in required)

    def get_required_config_keys(self) -> list[str]:
        """필수 설정 키 목록"""
        return []

    def get_optional_config_keys(self) -> list[str]:
        """선택적 설정 키 목록"""
        return []

    def describe(self) -> dict[str, Any]:
        """타입 설명 (디버깅/문서화용)"""
        return {
            "type": self.__class__.__name__,
            "supports_streaming": self.supports_streaming(),
            "required_config": self.get_required_config_keys(),
            "optional_config": self.get_optional_config_keys(),
        }
