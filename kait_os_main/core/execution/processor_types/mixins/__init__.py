"""Mixins for processor types"""

from .error_handling import (
    # Mixin
    ErrorHandlingMixin,
    ErrorResult,  # Legacy, deprecated
    # Data classes (DSL-Ready)
    ProcessorError,
    ProcessorErrorCode,
    # Factory functions
    create_processor_error,
    create_script_error,
    create_tool_error,
    create_validation_error,
)
from .recursion import RecursionMixin

__all__ = [
    # Mixins
    "RecursionMixin",
    "ErrorHandlingMixin",
    # Data classes
    "ProcessorError",
    "ProcessorErrorCode",
    "ErrorResult",  # Legacy
    # Factory functions
    "create_processor_error",
    "create_validation_error",
    "create_tool_error",
    "create_script_error",
]
