from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import BROWSER_RUNTIME_ARTIFACTS_API, BROWSER_SNAPSHOT_API, BROWSER_USE_SOURCE_API


def get_browser_use_source_api() -> Any:
    provider = require_provider(BROWSER_USE_SOURCE_API)
    return provider()


def get_browser_runtime_artifacts_api() -> Any:
    provider = require_provider(BROWSER_RUNTIME_ARTIFACTS_API)
    return provider()


def get_browser_snapshot_api() -> Any:
    provider = require_provider(BROWSER_SNAPSHOT_API)
    return provider()
