"""
KAIT AI OS Exception Hierarchy

This module defines all custom exceptions used throughout the application.
Following the ERROR_HANDLING_GUIDE.md principles:
1. Never hide errors - transform them
2. Preserve error context with 'from e'
3. Use appropriate error class for each layer
"""

from typing import Any


class KAITError(Exception):
    """
    Base exception for all KAIT-specific errors.
    All custom exceptions should inherit from this.
    """

    def __init__(self, message: str, detail: str | None = None, context: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.context = context or {}


# === User Input & Validation Errors (400 series) ===


class ValidationError(KAITError):
    """
    User input validation failed.
    HTTP Status: 400 Bad Request
    """

    pass


class InvalidRequestError(ValidationError):
    """Request format or parameters are invalid."""

    pass


# === Authentication & Authorization Errors (401/403) ===


class AuthenticationError(KAITError):
    """
    Authentication failed - user not identified.
    HTTP Status: 401 Unauthorized
    """

    pass


class AuthorizationError(KAITError):
    """
    User identified but lacks permission.
    HTTP Status: 403 Forbidden
    """

    pass


class TokenExpiredError(AuthenticationError):
    """JWT token has expired."""

    pass


class InvalidTokenError(AuthenticationError):
    """JWT token is invalid or malformed."""

    pass


# === Resource Errors (404) ===


class NotFoundError(KAITError):
    """
    Requested resource not found.
    HTTP Status: 404 Not Found
    """

    pass


class ProcessorNotFoundError(NotFoundError):
    """Processor with given ID not found."""

    pass


class PipelineNotFoundError(NotFoundError):
    """Pipeline with given ID not found."""

    pass


class UserNotFoundError(NotFoundError):
    """User with given ID not found."""

    pass


# === Service & Processing Errors (500 series) ===


class ServiceError(KAITError):
    """
    Generic service layer error.
    HTTP Status: 500 Internal Server Error
    """

    pass


class OrchestrationError(ServiceError):
    """Pipeline orchestration failed."""

    def __init__(
        self,
        message: str,
        pipeline_id: str | None = None,
        step: int | None = None,
        processor_id: str | None = None,
        **kwargs,
    ):
        context = {"pipeline_id": pipeline_id, "step": step, "processor_id": processor_id, **kwargs}
        super().__init__(message, context=context)


class ContextBuildError(ServiceError):
    """Context building failed."""

    pass


class ToolExecutionError(ServiceError):
    """Tool execution failed."""

    def __init__(self, message: str, tool_name: str | None = None, tool_args: dict | None = None, **kwargs):
        context = {"tool_name": tool_name, "tool_args": tool_args, **kwargs}
        super().__init__(message, context=context)


# === External Service Errors (503) ===


class ExternalServiceError(KAITError):
    """
    External API or service failed.
    HTTP Status: 503 Service Unavailable
    """

    pass


class LLMServiceError(ExternalServiceError):
    """LLM API (OpenAI, Google, Anthropic) failed."""

    def __init__(self, message: str, provider: str | None = None, model: str | None = None, **kwargs):
        context = {"provider": provider, "model": model, **kwargs}
        super().__init__(message, context=context)


class DatabaseError(ExternalServiceError):
    """
    Database operation failed.
    Usually wraps SQLAlchemy errors.
    """

    pass


# === Configuration Errors ===


class ConfigurationError(KAITError):
    """
    Configuration is invalid or missing.
    Usually fatal - app cannot start.
    """

    pass


class MissingEnvironmentError(ConfigurationError):
    """Required environment variable is missing."""

    def __init__(self, var_name: str):
        super().__init__(f"Missing required environment variable: {var_name}")
        self.var_name = var_name


class InvalidConfigurationError(ConfigurationError):
    """Configuration value is invalid."""

    pass


# === File & Resource Errors ===


class FileProcessingError(ServiceError):
    """File parsing or processing failed."""

    def __init__(self, message: str, file_path: str | None = None, file_type: str | None = None, **kwargs):
        context = {"file_path": file_path, "file_type": file_type, **kwargs}
        super().__init__(message, context=context)


class UnsupportedFileTypeError(FileProcessingError):
    """File type is not supported."""

    pass


# === Concurrency & State Errors ===


class ConcurrencyError(ServiceError):
    """Concurrency conflict detected."""

    pass


class ResourceLockError(ConcurrencyError):
    """Could not acquire resource lock."""

    pass


class StateError(ServiceError):
    """Invalid state transition or state conflict."""

    pass


# === Import & Circular Dependency Errors ===


class ImportError(ConfigurationError):
    """
    Module import failed - often indicates circular dependency.
    This is critical for debugging the "login 404" type issues.
    """

    def __init__(self, module_name: str, original_error: Exception | None = None):
        message = f"Failed to import module: {module_name}"
        if original_error:
            message += f" - {original_error}"
        super().__init__(message)
        self.module_name = module_name
        self.original_error = original_error


# === Rate Limiting & Quota Errors ===


class RateLimitError(ServiceError):
    """
    Rate limit exceeded.
    HTTP Status: 429 Too Many Requests
    """

    def __init__(self, message: str = "Rate limit exceeded", retry_after: int | None = None, **kwargs):
        context = {"retry_after": retry_after, **kwargs}
        super().__init__(message, context=context)


class QuotaExceededError(ServiceError):
    """Usage quota exceeded."""

    pass


# === Utility Functions ===


def wrap_external_error(error: Exception, service_name: str) -> ExternalServiceError:
    """
    Wrap external service errors with context.

    Usage:
        try:
            response = await external_api.call()
        except HttpError as e:
            raise wrap_external_error(e, "WeatherAPI")
    """
    return ExternalServiceError(
        f"{service_name} failed: {str(error)}",
        detail=str(error),
        context={"service": service_name, "original_error": type(error).__name__},
    )


def ensure_error_chain(new_error: KAITError, original_error: Exception) -> KAITError:
    """
    Ensure error chain is preserved.

    Usage:
        try:
            await risky_operation()
        except Exception as e:
            new_error = ServiceError("Operation failed")
            raise ensure_error_chain(new_error, e)
    """
    if new_error.__cause__ is None:
        new_error.__cause__ = original_error
    return new_error
