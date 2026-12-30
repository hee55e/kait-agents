"""Compatibility re-export for Redis asyncio lifecycle helpers."""

from __future__ import annotations

from kait_os_main.core.common.redis_lifecycle import close_redis_async_resource

__all__ = ["close_redis_async_resource"]
