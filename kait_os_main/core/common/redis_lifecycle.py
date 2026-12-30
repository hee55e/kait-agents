"""Redis asyncio lifecycle helpers.

redis-py asyncio clients/pubsub objects can leave open stream writers when a
client is created and a later startup probe fails before the owner stores the
client.  Centralize best-effort close semantics so failure and shutdown paths do
not silently leak connections.
"""

from __future__ import annotations

import inspect
from typing import Any


def _call_close_method(close_method: Any) -> tuple[Any, bool]:
    """Call a redis close/aclose method.

    Returns whether the method itself accepted an explicit connection-pool close
    request.  PubSub close methods do not own the parent Redis pool, so callers
    must not disconnect the pool as a generic follow-up for every redis object.
    """

    try:
        signature = inspect.signature(close_method)
    except (TypeError, ValueError):
        return close_method(), False

    if "close_connection_pool" in signature.parameters:
        return close_method(close_connection_pool=True), True
    return close_method(), False


async def close_redis_async_resource(resource: Any) -> None:
    """Close a redis asyncio resource using the strongest safe API available.

    - Prefers ``aclose()`` over deprecated ``close()``.
    - Passes ``close_connection_pool=True`` when the redis-py method supports it.

    The helper is intentionally tolerant of older redis-py objects and test
    doubles: both async and sync close implementations are accepted.
    """

    if resource is None:
        return

    close_method = getattr(resource, "aclose", None) or getattr(resource, "close", None)
    if close_method is None:
        return

    result, _ = _call_close_method(close_method)
    if inspect.isawaitable(result):
        await result
