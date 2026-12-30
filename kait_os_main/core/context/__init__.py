"""
Core Context Module
프롬프트 컨텍스트 구성과 필터 체인 관리를 담당하는 핵심 컨텍스트 엔진
"""

from __future__ import annotations

from typing import Any

__all__ = ["ContextBuilder"]


def __getattr__(name: str) -> Any:
    if name == "ContextBuilder":
        from .builder import ContextBuilder

        return ContextBuilder
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
