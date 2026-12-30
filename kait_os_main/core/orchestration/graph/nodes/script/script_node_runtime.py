"""Sandbox runtime helpers for ScriptNode."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from kait_os_main.core.runtime.service_ports import get_python_sandbox
from kait_os_main.core.sandbox.base import SandboxStatus
from kait_os_main.core.sandbox.presets import (
    PRESET_SCRIPT_NODE,
    build_sandbox_config_from_preset,
)


def _raise_for_sandbox_failure(*, status: Any, error_message: str | None, timeout_seconds: float) -> None:
    status_value = status.value if hasattr(status, "value") else str(status)
    message = error_message or "unknown sandbox error"

    if status == SandboxStatus.TIMEOUT or status_value == SandboxStatus.TIMEOUT.value:
        raise TimeoutError(f"Script execution timeout ({timeout_seconds}s)")
    if status == SandboxStatus.PERMISSION_DENIED or status_value == SandboxStatus.PERMISSION_DENIED.value:
        raise RuntimeError(f"Script execution denied: {message}")
    raise RuntimeError(f"Script execution failed ({status_value}): {message}")


async def execute_script_sandboxed(
    *,
    code: str,
    input_data: Any,
    exec_context: dict[str, Any],
    timeout_seconds: float,
    logger: logging.Logger,
    use_isolation: bool = False,
    allowed_modules: Iterable[str] | None = None,
    max_memory_mb: int | None = None,
    preset_name: str = PRESET_SCRIPT_NODE,
) -> Any:
    """
    ScriptNode 런타임 실행 (SandboxInterface 단일 경로)

    보안은 AST 정적 분석 + allowed_modules 화이트리스트 + 제한된 builtins로 제공한다.
    실행 격리 여부는 preset/config 계약을 그대로 따른다.
    """
    sandbox_config = build_sandbox_config_from_preset(
        preset_name,
        timeout_seconds=timeout_seconds,
        allowed_modules=allowed_modules,
        use_isolation=use_isolation,
        max_memory_mb=max_memory_mb,
    )

    sandbox = get_python_sandbox(config=sandbox_config)

    sandbox_result = await sandbox.execute(
        code,
        {
            "input_data": input_data,
            "ctx": exec_context,
        },
    )
    if sandbox_result.status == SandboxStatus.SUCCESS:
        return sandbox_result.output

    logger.warning(
        "[ScriptNode] Sandbox execution failed: status=%s, error=%s",
        getattr(sandbox_result.status, "value", sandbox_result.status),
        sandbox_result.error_message,
    )
    _raise_for_sandbox_failure(
        status=sandbox_result.status,
        error_message=sandbox_result.error_message,
        timeout_seconds=float(sandbox_config.timeout_seconds),
    )
    return None
