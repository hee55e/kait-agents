from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any


async def run_governance_after_terminal_persistence(
    *,
    persist_terminal: Callable[[], Awaitable[bool]],
    governance_hook: Callable[[bool], Awaitable[Any]],
) -> Any:
    """Execute governance hook only after terminal persistence returns.

    This is a testable ordering seam. It is not attached to the conversation
    terminal path until a later integration step.
    """

    persistence_completed = await persist_terminal()
    return await governance_hook(bool(persistence_completed))
