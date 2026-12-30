"""
OpenAI Provider Package
"""

from __future__ import annotations

from typing import Any

__all__ = ["OpenAIProvider"]


def __getattr__(name: str) -> Any:
    """
    Lazy attribute loading to avoid importing optional heavy dependencies
    (like the `openai` SDK) unless the provider is actually used.
    """
    if name != "OpenAIProvider":
        raise AttributeError(name)

    from .provider import OpenAIProvider as _OpenAIProvider

    return _OpenAIProvider
