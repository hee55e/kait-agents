"""
Sandbox Factory (Runtime wiring)

Core 내부의 실행 로직은 구체 샌드박스 구현을 직접 import 하지 않는다.
프로필 기반으로 적절한 SandboxInterface 구현을 선택한다.
"""

from __future__ import annotations

from collections.abc import Callable

from kait_os_main.core.interfaces.sandbox import SandboxInterface
from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    PROFILE_CLOUD_STRICT,
    get_active_capability_profile,
)
from kait_os_main.core.sandbox.base import SandboxConfig

_SANDBOX_PROVIDER_OVERRIDE: Callable[[SandboxConfig | None], SandboxInterface] | None = None


def set_sandbox_provider_override(provider: Callable[[SandboxConfig | None], SandboxInterface]) -> None:
    global _SANDBOX_PROVIDER_OVERRIDE
    _SANDBOX_PROVIDER_OVERRIDE = provider


def clear_sandbox_provider_override() -> None:
    global _SANDBOX_PROVIDER_OVERRIDE
    _SANDBOX_PROVIDER_OVERRIDE = None


def get_python_sandbox(*, config: SandboxConfig | None = None) -> SandboxInterface:
    if _SANDBOX_PROVIDER_OVERRIDE is not None:
        return _SANDBOX_PROVIDER_OVERRIDE(config)

    profile = get_active_capability_profile()
    if profile.name == PROFILE_CLOUD_STRICT:
        from kait_os_main.platforms.cloud.implementations.docker_sandbox import DockerSandbox

        return DockerSandbox()

    if profile.name == PROFILE_CLIENT_LOCAL and is_truthy_env_var(
        "KAIT_LOCAL_UNRESTRICTED_SANDBOX", default="false"
    ):
        from kait_os_main.platforms.client.implementations.unrestricted_sandbox import UnrestrictedSandbox

        return UnrestrictedSandbox(config)

    from kait_os_main.platforms.client.implementations.local_sandbox import LocalSandbox

    return LocalSandbox(config)
