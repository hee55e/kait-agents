"""
Client Local Sandbox Implementation

현재 repo의 `core.sandbox.python_sandbox.PythonSandbox` 구현을 "Client 전용 구현체"로 래핑한다.
향후 core/sandbox 구현체를 platforms로 이동하더라도, 계약(SandboxInterface)은 유지한다.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.interfaces.sandbox import SandboxInterface
from kait_os_main.core.sandbox.base import SandboxConfig, SandboxResult, SandboxStatus
from kait_os_main.core.sandbox.python_sandbox import PythonSandbox


class LocalSandbox(SandboxInterface):
    def __init__(self, config: SandboxConfig | None = None):
        self._impl: PythonSandbox | None = None
        self._init_error: str | None = None
        try:
            self._impl = PythonSandbox(config)
        except Exception as e:
            # Fail-closed: if sandbox init fails, do not execute user code.
            self._init_error = str(e)

    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        if self._impl is None:
            return SandboxResult(
                status=SandboxStatus.PERMISSION_DENIED,
                output=None,
                stdout="",
                stderr="",
                error_message=f"LocalSandbox unavailable (fail-closed): {self._init_error}",
            )
        return await self._impl.execute(code, context)

    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        if self._impl is None:
            return False, f"LocalSandbox unavailable (fail-closed): {self._init_error}"
        return await self._impl.validate_code(code)
