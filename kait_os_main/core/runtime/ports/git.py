from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import GIT_SERVICE_API


def get_git_service_api() -> Any:
    provider = require_provider(GIT_SERVICE_API)
    return provider()
