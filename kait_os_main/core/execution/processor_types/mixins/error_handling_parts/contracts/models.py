from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kait_os_main.core.common.enums import SegmentType

from .codes import ProcessorErrorCode


@dataclass
class ProcessorError:
    """
    프로세서 에러를 표현하는 통합 데이터 클래스.
    """

    operation_name: str
    error_message: str
    error_code: ProcessorErrorCode | str = ProcessorErrorCode.UNKNOWN_ERROR
    error_type: str = "error"

    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    step: int | None = None
    node_id: str | None = None
    processor_name: str | None = None

    recoverable: bool = True
    retry_info: dict[str, Any] | None = None
    context: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        error_code_value = (
            self.error_code.value if isinstance(self.error_code, ProcessorErrorCode) else str(self.error_code)
        )
        result: dict[str, Any] = {
            "type": "error",
            "error": self.error_message,
            "error_code": error_code_value,
            "error_type": self.error_type,
            "operation": self.operation_name,
            "timestamp": self.timestamp,
            "recoverable": self.recoverable,
        }
        if self.step is not None:
            result["step"] = self.step
        if self.node_id:
            result["node_id"] = self.node_id
        if self.processor_name:
            result["processor_name"] = self.processor_name
        if self.retry_info:
            result["retry_info"] = self.retry_info
        if self.context:
            result["context"] = self.context
        return result

    def to_segment(self) -> dict[str, Any]:
        return {
            "type": SegmentType.ERROR.value,
            "content": self.error_message,
            "persist": True,
            "stream": True,
            "timestamp": self.timestamp,
            "step": self.step,
            "node_id": self.node_id,
            "processor_name": self.processor_name,
            "error": self.error_message,
            "error_code": (
                self.error_code.value if isinstance(self.error_code, ProcessorErrorCode) else str(self.error_code)
            ),
            "error_type": self.error_type,
            "operation": self.operation_name,
            "recoverable": self.recoverable,
            "style": {
                "icon": "alert-circle",
                "color": "error",
                "collapsible": True,
            },
        }


@dataclass
class ErrorResult:
    """
    에러 처리 결과를 표현하는 데이터 클래스.

    DEPRECATED: ProcessorError를 대신 사용하세요.
    """

    operation_name: str
    error_message: str
    error_type: str = "error"

    should_retry: bool = False
    continued: bool = False
    retries_exhausted: bool = False

    retry_count: int = 0
    max_retries: int = 0

    metadata: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "tool": self.operation_name,
            "error": self.error_message,
            "type": self.error_type,
        }

        if self.should_retry:
            result["should_retry"] = True
            result["retry_count"] = self.retry_count
            result["max_retries"] = self.max_retries

        if self.continued:
            result["continued"] = True

        if self.retries_exhausted:
            result["retries_exhausted"] = True
            result["max_retries"] = self.max_retries

        if self.metadata:
            result.update(self.metadata)
        return result

    def to_processor_error(self) -> ProcessorError:
        retry_info = None
        if self.should_retry or self.retries_exhausted:
            retry_info = {
                "should_retry": self.should_retry,
                "retry_count": self.retry_count,
                "max_retries": self.max_retries,
                "retries_exhausted": self.retries_exhausted,
            }
        return ProcessorError(
            operation_name=self.operation_name,
            error_message=self.error_message,
            error_type=self.error_type,
            recoverable=self.should_retry or not self.retries_exhausted,
            retry_info=retry_info,
            context=self.metadata,
        )
