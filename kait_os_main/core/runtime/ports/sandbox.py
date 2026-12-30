from __future__ import annotations

from typing import Any

from kait_os_main.core.sandbox.base import SandboxConfig

from ._helpers import require_provider
from .keys import PYTHON_SANDBOX


def get_python_sandbox(*, config: SandboxConfig | None = None) -> Any:
    provider = require_provider(PYTHON_SANDBOX)
    return provider(config=config)
