"""
Core configuration module
"""

from .lazy_loading import (
    LAZY_LOADING_CONFIG,
    USE_LAZY_LOADING,
    get_preload_tools,
    is_lazy_loading_enabled,
    should_clear_cache,
)

__all__ = [
    "is_lazy_loading_enabled",
    "get_preload_tools",
    "should_clear_cache",
    "USE_LAZY_LOADING",
    "LAZY_LOADING_CONFIG",
]
