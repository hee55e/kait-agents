from __future__ import annotations

from typing import Any

from ..contracts import ProcessorError, ProcessorErrorCode


def create_processor_error(
    operation_name: str,
    error_message: str,
    error_code: ProcessorErrorCode | str = ProcessorErrorCode.EXECUTION_FAILED,
    error_type: str = "error",
    *,
    step: int | None = None,
    node_id: str | None = None,
    processor_name: str | None = None,
    recoverable: bool = True,
    context: dict[str, Any] | None = None,
) -> ProcessorError:
    return ProcessorError(
        operation_name=operation_name,
        error_message=error_message,
        error_code=error_code,
        error_type=error_type,
        step=step,
        node_id=node_id,
        processor_name=processor_name,
        recoverable=recoverable,
        context=context,
    )


def create_validation_error(
    operation_name: str,
    error_message: str,
    *,
    field_name: str | None = None,
    expected_type: str | None = None,
    actual_value: Any | None = None,
    **kwargs: Any,
) -> ProcessorError:
    context: dict[str, Any] = {}
    if field_name:
        context["field"] = field_name
    if expected_type:
        context["expected_type"] = expected_type
    if actual_value is not None:
        context["actual_value"] = str(actual_value)[:100]

    return create_processor_error(
        operation_name=operation_name,
        error_message=error_message,
        error_code=ProcessorErrorCode.VALIDATION_INVALID_INPUT,
        error_type="validation_error",
        recoverable=False,
        context=context if context else None,
        **kwargs,
    )


def create_tool_error(
    tool_name: str,
    error_message: str,
    *,
    error_code: ProcessorErrorCode | str = ProcessorErrorCode.EXECUTION_FAILED,
    **kwargs: Any,
) -> ProcessorError:
    return create_processor_error(
        operation_name=tool_name,
        error_message=error_message,
        error_code=error_code,
        error_type="tool_error",
        **kwargs,
    )


def create_script_error(
    script_name: str,
    error_message: str,
    *,
    error_code: ProcessorErrorCode | str = ProcessorErrorCode.EXECUTION_SCRIPT_ERROR,
    **kwargs: Any,
) -> ProcessorError:
    return create_processor_error(
        operation_name=script_name,
        error_message=error_message,
        error_code=error_code,
        error_type="script_error",
        **kwargs,
    )
