"""Checkpoint store lifecycle helpers."""

from __future__ import annotations

import inspect
import logging
from typing import Any


logger = logging.getLogger(__name__)


async def close_checkpoint_store(checkpoint_store: Any) -> None:
    """Best-effort close for checkpoint store implementations that own resources.

    Most checkpoint stores are DB/session-backed or in-memory and do not need an
    explicit close. Redis-backed stores own an asyncio Redis client and expose
    ``aclose()``; temporary call-site stores must close that client when the
    store is not handed to a longer-lived owner.
    """

    if checkpoint_store is None:
        return

    close_method = getattr(checkpoint_store, "aclose", None)
    if close_method is None:
        return

    try:
        result = close_method()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        logger.debug("Error closing checkpoint store %s: %s", type(checkpoint_store).__name__, exc)
