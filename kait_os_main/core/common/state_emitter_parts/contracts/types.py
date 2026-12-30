from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

SSECallback = Callable[[str], Awaitable[None]]

class StateEventChannelPort(Protocol):
    async def publish(self, user_id: str, event: Any) -> None: ...


__all__ = [
    "SSECallback",
    "StateEventChannelPort",
]
