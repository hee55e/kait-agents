"""Shared toolsmith context fallback helper."""

from __future__ import annotations

from typing import Any


def get_context_with_fallback(context: dict[str, Any] | None = None) -> dict[str, Any]:
    if context and context.get("db"):
        return context

    from kait_os_main.tools.tool_context import get_tool_execution_context

    tool_ctx = get_tool_execution_context()
    if not tool_ctx:
        return context or {}

    merged = {**tool_ctx}
    if context:
        for key, value in context.items():
            if value is not None:
                merged[key] = value
    return merged


__all__ = ["get_context_with_fallback"]
