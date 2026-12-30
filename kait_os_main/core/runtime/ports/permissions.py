from __future__ import annotations

from ._helpers import require_provider
from .contracts import (
    PermissionLevelEnumPort,
    ToolPermissionErrorTypePort,
    ToolPermissionServicePort,
)
from .keys import PERMISSION_LEVEL_ENUM, TOOL_PERMISSION_ERROR_TYPE, TOOL_PERMISSION_SERVICE


def get_tool_permission_service() -> ToolPermissionServicePort:
    provider = require_provider(TOOL_PERMISSION_SERVICE)
    return provider()


def get_permission_level_enum() -> PermissionLevelEnumPort:
    provider = require_provider(PERMISSION_LEVEL_ENUM)
    return provider()


def get_tool_permission_error_type() -> ToolPermissionErrorTypePort:
    provider = require_provider(TOOL_PERMISSION_ERROR_TYPE)
    return provider()
