from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import ASSET_CONTRACT_ERROR_TYPE, ASSETS_SERVICE


def get_assets_service() -> Any:
    provider = require_provider(ASSETS_SERVICE)
    return provider()


def get_asset_contract_error_type() -> type[Exception]:
    provider = require_provider(ASSET_CONTRACT_ERROR_TYPE)
    error_type = provider()
    if not isinstance(error_type, type) or not issubclass(error_type, Exception):
        raise TypeError("asset_contract_error_type runtime port must resolve to an Exception type")
    return error_type
