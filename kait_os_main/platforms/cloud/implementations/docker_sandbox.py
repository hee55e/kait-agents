"""
Cloud Sandbox Implementation (Stub)

목표:
- Cloud(특히 strict profile)에서는 In-Process 샌드박스를 사용하지 않는다.
- 강격리 실행(Docker/gVisor 등)을 붙일 수 있는 "선택 지점"을 먼저 고정한다.

현재는 구조/계약만 제공하고, 실제 실행은 fail-closed 한다.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.interfaces.sandbox import SandboxInterface
from kait_os_main.core.sandbox.base import SandboxResult, SandboxStatus


class DockerSandbox(SandboxInterface):
    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        return SandboxResult(
            status=SandboxStatus.PERMISSION_DENIED,
            output=None,
            stdout="",
            stderr="",
            error_message=(
                "DockerSandbox not implemented. "
                "In 'cloud_strict', in-process sandbox execution is disabled (fail-closed)."
            ),
        )

    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        return False, "DockerSandbox not implemented"
