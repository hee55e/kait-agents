"""Cost-control service error contract."""

from __future__ import annotations


class CostControlNotFoundError(LookupError):
    """Raised when a user-scoped cost-control mutation target does not exist."""


class CostControlConflictError(ValueError):
    """Raised when an idempotency key is reused with a different payload."""
