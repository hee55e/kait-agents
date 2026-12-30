"""Runtime data models and exceptions for terminal service."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from uuid import UUID

from ...session import TerminalSession


class TerminalCapacityError(RuntimeError):
    """Raised when terminal pool is at capacity."""


class TerminalSpawnError(RuntimeError):
    """Raised when terminal spawn fails for reasons other than capacity."""


def _resolve_terminal_buffer_size() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_BUFFER_SIZE", "2000000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 2_000_000
    return max(100_000, min(parsed, 50_000_000))


def _resolve_terminal_max_wait_ms() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_MAX_WAIT_MS", "300000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 300000
    return max(1000, min(parsed, 300000))


@dataclass
class TerminalRuntimeConfig:
    """Configuration for terminal runtime service."""

    max_terminals_per_user: int = 5
    terminal_ttl_seconds: int = 3600  # 1 hour
    buffer_size: int = field(default_factory=_resolve_terminal_buffer_size)
    max_wait_ms: int = field(default_factory=_resolve_terminal_max_wait_ms)
    cleanup_interval: int = 60  # Check every minute
    max_input_size: int = 0  # 0 disables the hard per-input cap


@dataclass
class UserTerminalPool:
    """Per-user terminal pool."""

    user_id: UUID
    terminals: dict[UUID, TerminalSession] = field(default_factory=dict)
    max_terminals: int = 5

    def add(self, session: TerminalSession) -> bool:
        """Add terminal to pool. Returns False if at capacity."""
        if len(self.terminals) >= self.max_terminals:
            return False
        self.terminals[session.terminal_id] = session
        return True

    def remove(self, terminal_id: UUID) -> TerminalSession | None:
        """Remove and return terminal from pool."""
        return self.terminals.pop(terminal_id, None)

    def get(self, terminal_id: UUID) -> TerminalSession | None:
        """Get terminal by ID."""
        return self.terminals.get(terminal_id)

    def list_all(self) -> list[TerminalSession]:
        """List all terminals in pool."""
        return list(self.terminals.values())

    @property
    def count(self) -> int:
        """Number of terminals in pool."""
        return len(self.terminals)


__all__ = [
    "TerminalCapacityError",
    "TerminalSpawnError",
    "TerminalRuntimeConfig",
    "UserTerminalPool",
]
