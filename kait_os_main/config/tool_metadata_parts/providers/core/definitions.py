from __future__ import annotations

from typing import Any

from ..contracts.advanced import ADVANCED_PROVIDER_METADATA
from ..contracts.common import COMMON_PROVIDER_METADATA
from ..contracts.system import SYSTEM_PROVIDER_METADATA

PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    **COMMON_PROVIDER_METADATA,
    **ADVANCED_PROVIDER_METADATA,
    **SYSTEM_PROVIDER_METADATA,
}
