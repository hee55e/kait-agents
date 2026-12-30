from __future__ import annotations

"""Compatibility wrapper for the Layer 0 message token cache owner.

Historical import path kept for backward compatibility:
`kait_os_main.core.execution.caching.message_token_cache`

Canonical owner moved to:
`kait_os_main.core.common.message_token_cache`
"""

from kait_os_main.core.common.message_token_cache import (
    CacheStats,
    MessageTokenCache,
    get_shared_message_token_cache,
)

__all__ = ["MessageTokenCache", "CacheStats", "get_shared_message_token_cache"]
