"""
Terminal Runtime Service Package

UI-independent terminal process management with:
- OutputBuffer for reconnection support
- TerminalSession for process lifecycle
- ANSIParser for multiple output modes
- TerminalRuntimeService singleton for coordination
"""

from .ansi_parser import ANSIMode, ANSIParser
from .buffer import OutputBuffer
from .runtime_service import (
    TerminalCapacityError,
    TerminalRuntimeService,
    TerminalSpawnError,
    get_terminal_runtime,
)
from .session import TerminalConfig, TerminalSession, TerminalStatus

__all__ = [
    "OutputBuffer",
    "TerminalSession",
    "TerminalStatus",
    "TerminalConfig",
    "ANSIParser",
    "ANSIMode",
    "TerminalRuntimeService",
    "TerminalCapacityError",
    "TerminalSpawnError",
    "get_terminal_runtime",
]
