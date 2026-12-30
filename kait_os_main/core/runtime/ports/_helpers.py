from __future__ import annotations

from typing import Any

from kait_os_main.core.runtime.registry import RuntimePortRegistry


def require_provider(name: str) -> Any:
    return RuntimePortRegistry.get_instance().require_provider(name)
