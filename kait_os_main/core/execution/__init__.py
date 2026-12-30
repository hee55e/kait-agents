"""
Core Execution Module
프로세서 실행과 도구 호출을 담당하는 핵심 실행 엔진

Architecture:
- ProcessorRouter: 타입 기반 라우팅 시스템 (메인 진입점)
- ProcessorTypes: LLM, Tool, API 등 각 타입별 실행 로직
- RecursionMixin: 재귀 실행을 위한 공통 믹스인
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .config import DEFAULT_CONFIG, ExecutorConfig, get_config

__all__ = [
    "ProcessorRouter",
    "ExecutorConfig",
    "DEFAULT_CONFIG",
    "get_config",
]


def __getattr__(name: str) -> Any:
    """Lazily expose the router without triggering registry discovery on submodule imports."""
    if name != "ProcessorRouter":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module = import_module("kait_os_main.core.execution.processor_router")
    value = module.ProcessorRouter
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
