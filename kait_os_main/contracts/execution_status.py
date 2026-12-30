"""Execution status string contract (SSOT)."""

from __future__ import annotations


class ExecutionStatusValues:
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMEOUT = "timeout"


ALL_EXECUTION_STATUSES = frozenset(
    {
        ExecutionStatusValues.PENDING,
        ExecutionStatusValues.RUNNING,
        ExecutionStatusValues.COMPLETED,
        ExecutionStatusValues.FAILED,
        ExecutionStatusValues.INTERRUPTED,
        ExecutionStatusValues.TIMEOUT,
    }
)


__all__ = ["ExecutionStatusValues", "ALL_EXECUTION_STATUSES"]
