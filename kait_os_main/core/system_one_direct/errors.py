"""Sanitized failures without provider data."""
class SystemOneError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int | None = None, retryable: bool = False, retry_after_seconds: float | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
