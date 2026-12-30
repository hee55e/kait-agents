from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import SHELL_CONFIG_LOADER


async def load_shell_config(context: dict[str, Any] | None = None) -> Any:
    provider = require_provider(SHELL_CONFIG_LOADER)
    return await provider(context)
