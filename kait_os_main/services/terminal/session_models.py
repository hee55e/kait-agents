"""
Shared models for terminal sessions.
"""

from dataclasses import dataclass, field
from enum import Enum

from .ansi_parser import ANSIMode


class TerminalStatus(str, Enum):
    """Terminal session status."""

    PENDING = "pending"
    RUNNING = "running"
    EXITED = "exited"
    TERMINATED = "terminated"
    TIMEOUT = "timeout"
    ERROR = "error"


@dataclass
class TerminalConfig:
    """Terminal configuration."""

    shell: str = ""
    shell_mode: str = "auto"
    shell_candidates: list[str] = field(default_factory=list)
    strict_shell_selection: bool = False
    working_dir: str | None = None
    allowed_working_directories: list[str] = field(default_factory=list)
    sandbox_root: str | None = None
    env_vars: dict[str, str] = field(default_factory=dict)
    cols: int = 120
    rows: int = 40
    ansi_mode: ANSIMode = ANSIMode.INTERPRETED
