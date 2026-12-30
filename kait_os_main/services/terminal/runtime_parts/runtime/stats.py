"""Statistics helpers for terminal runtime service."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from ...session import TerminalSession
from ..contracts.models import TerminalRuntimeConfig


def build_runtime_stats(
    *,
    config: TerminalRuntimeConfig,
    sessions: Mapping[UUID, TerminalSession],
    user_pool_count: int,
) -> dict:
    """Build serialized runtime statistics payload."""
    total_terminals = len(sessions)
    active = sum(1 for session in sessions.values() if session.is_alive)

    return {
        "total_terminals": total_terminals,
        "active_terminals": active,
        "users_with_terminals": user_pool_count,
        "config": {
            "max_per_user": config.max_terminals_per_user,
            "ttl_seconds": config.terminal_ttl_seconds,
            "buffer_size": config.buffer_size,
        },
    }


__all__ = ["build_runtime_stats"]
