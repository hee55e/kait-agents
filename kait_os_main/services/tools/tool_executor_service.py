"""
Tool Executor Service Interface

This module provides the public API for tool execution functionality.
It serves as the application layer interface to the tool execution system.

Architecture:
- services/tool_executor_service.py: Public API interface (this file)
- tools/tool_executor.py: Core tool execution implementation
"""

from kait_os_main.tools.tool_executor import (
    ToolExecutorService,
    get_client_secrets,
    get_execution_logs,
    set_client_secrets,
    set_execution_logs,
)
from kait_os_main.tools.tool_context import reset_tool_context

__all__ = [
    "ToolExecutorService",
    "get_client_secrets",
    "set_client_secrets",
    "get_execution_logs",
    "set_execution_logs",
    "reset_tool_context",
]

# This is the official public interface for tool execution.
# External code should import from here for consistent API access.
