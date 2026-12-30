"""Compatibility re-export for runtime observability helpers."""

from kait_os_main.core.common.observability import close_execution_trace_handles, emit_execution_trace

__all__ = ["close_execution_trace_handles", "emit_execution_trace"]
