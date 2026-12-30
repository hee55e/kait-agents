"""
Sandbox Interface (Core contract)

Core는 샌드박스 구현(Docker, gVisor 등)을 몰라야 한다.
이 파일은 "계약(Contract)"만 정의한다.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from kait_os_main.core.sandbox.base import SandboxResult


@runtime_checkable
class SandboxInterface(Protocol):
    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult: ...

    async def validate_code(self, code: str) -> tuple[bool, str | None]: ...
