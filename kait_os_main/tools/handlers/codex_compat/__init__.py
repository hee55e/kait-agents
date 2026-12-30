"""Codex compatibility handlers exposed through UTCP native module loading."""

from .tools import (
    apply_patch,
    exec_command,
    list,
    list_mcp_resource_templates,
    list_mcp_resources,
    parallel,
    read,
    read_mcp_resource,
    search,
    session_status,
    write_stdin,
)

__all__ = [
    "exec_command",
    "write_stdin",
    "session_status",
    "apply_patch",
    "list",
    "read",
    "search",
    "parallel",
    "list_mcp_resources",
    "list_mcp_resource_templates",
    "read_mcp_resource",
]
