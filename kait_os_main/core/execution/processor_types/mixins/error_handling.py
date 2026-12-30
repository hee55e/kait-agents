"""
Error handling public facade for processor mixins.

외부 모듈은 이 파일만 통해 에러 처리 계약을 사용한다.
"""

from .error_handling_parts import (
    ErrorHandlingMixin,
    ErrorResult,
    ProcessorError,
    ProcessorErrorCode,
    create_processor_error,
    create_script_error,
    create_tool_error,
    create_validation_error,
)

__all__ = [
    "ErrorHandlingMixin",
    "ProcessorError",
    "ProcessorErrorCode",
    "ErrorResult",
    "create_processor_error",
    "create_validation_error",
    "create_tool_error",
    "create_script_error",
]
