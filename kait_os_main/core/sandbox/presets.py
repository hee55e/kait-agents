"""Sandbox preset SSOT.

샌드박스 기본 계약(timeout/modules/memory)을 한 곳에서 정의한다.
개별 호출부는 preset + override만 전달한다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .base import SandboxConfig
from kait_os_main.core.common.env_flags import coerce_bool_value

PRESET_SCRIPT_NODE = "script_node"
PRESET_SANDBOX_NODE = "sandbox_node"
PRESET_SANDBOX_FILTER = "sandbox_filter"
PRESET_TOOL_EXECUTOR_USER_CODE = "tool_executor_user_code"


@dataclass(frozen=True)
class SandboxPreset:
    timeout_seconds: float
    max_memory_mb: int
    allowed_modules: tuple[str, ...]
    allow_network: bool = False
    allow_filesystem_read: bool = False
    allow_filesystem_write: bool = False
    use_isolation: bool = False   # 프로세스 격리 불필요 (AST + 모듈 화이트리스트로 충분)


_PRESETS: dict[str, SandboxPreset] = {
    PRESET_SCRIPT_NODE: SandboxPreset(
        timeout_seconds=5,
        max_memory_mb=128,
        allowed_modules=("json", "datetime", "math", "re", "collections", "itertools", "time"),
    ),
    PRESET_SANDBOX_NODE: SandboxPreset(
        timeout_seconds=5,
        max_memory_mb=128,
        allowed_modules=("json", "datetime", "math", "re"),
    ),
    PRESET_SANDBOX_FILTER: SandboxPreset(
        timeout_seconds=5,
        max_memory_mb=128,
        allowed_modules=("json", "datetime", "re", "math", "collections", "itertools"),
    ),
    PRESET_TOOL_EXECUTOR_USER_CODE: SandboxPreset(
        timeout_seconds=30,
        max_memory_mb=128,
        allowed_modules=(
            "json",
            "math",
            "datetime",
            "re",
            "collections",
            "itertools",
            "typing",
            "dataclasses",
            "functools",
            "operator",
        ),
    ),
}


def get_sandbox_preset(name: str) -> SandboxPreset:
    preset = _PRESETS.get(name)
    if preset is None:
        raise ValueError(f"Unknown sandbox preset: {name}")
    return preset


def list_sandbox_presets() -> tuple[str, ...]:
    return tuple(_PRESETS.keys())


def build_sandbox_config_from_preset(
    preset_name: str,
    *,
    timeout_seconds: Any | None = None,
    max_memory_mb: Any | None = None,
    allowed_modules: Any | None = None,
    allow_network: Any | None = None,
    allow_filesystem_read: Any | None = None,
    allow_filesystem_write: Any | None = None,
    use_isolation: Any | None = None,
) -> SandboxConfig:
    preset = get_sandbox_preset(preset_name)

    return SandboxConfig(
        timeout_seconds=_normalize_positive_float(timeout_seconds, preset.timeout_seconds),
        max_memory_mb=_normalize_positive_int(max_memory_mb, preset.max_memory_mb),
        allowed_modules=_normalize_allowed_modules(allowed_modules, preset.allowed_modules),
        allow_network=coerce_bool_value(allow_network, default=preset.allow_network),
        allow_filesystem_read=coerce_bool_value(allow_filesystem_read, default=preset.allow_filesystem_read),
        allow_filesystem_write=coerce_bool_value(allow_filesystem_write, default=preset.allow_filesystem_write),
        use_isolation=coerce_bool_value(use_isolation, default=preset.use_isolation),
    )


def _normalize_positive_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    return parsed if parsed > 0 else float(default)


def _normalize_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return int(default)
    return parsed if parsed > 0 else int(default)


def _normalize_allowed_modules(value: Any, default: Iterable[str]) -> list[str]:
    if value is None:
        return list(default)
    if isinstance(value, str):
        modules = [part.strip() for part in value.split(",") if part.strip()]
        return modules or list(default)
    if isinstance(value, (list, tuple, set)):
        modules = [str(item).strip() for item in value if str(item).strip()]
        return modules or list(default)
    return list(default)
