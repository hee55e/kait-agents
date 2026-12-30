from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import (
    TERMINAL_APPEND_ENTER,
    TERMINAL_ANSI_MODE,
    TERMINAL_CAPACITY_ERROR,
    TERMINAL_CONFIG,
    TERMINAL_CONFIG_LOADER,
    TERMINAL_RUNTIME,
    TERMINAL_SHELL_RESOLVER,
    TERMINAL_SPAWN_ERROR,
)


def get_terminal_runtime() -> Any:
    provider = require_provider(TERMINAL_RUNTIME)
    return provider()


def get_terminal_ansi_mode_enum() -> Any:
    provider = require_provider(TERMINAL_ANSI_MODE)
    return provider()


def build_terminal_config(**kwargs: Any) -> Any:
    provider = require_provider(TERMINAL_CONFIG)
    return provider(**kwargs)


async def load_terminal_config(context: dict[str, Any] | None = None) -> Any:
    provider = require_provider(TERMINAL_CONFIG_LOADER)
    return await provider(context)


def get_terminal_capacity_error_type() -> type[Exception]:
    provider = require_provider(TERMINAL_CAPACITY_ERROR)
    return provider()


def get_terminal_spawn_error_type() -> type[Exception]:
    provider = require_provider(TERMINAL_SPAWN_ERROR)
    return provider()


def resolve_terminal_shell(shell: str = "") -> str:
    provider = require_provider(TERMINAL_SHELL_RESOLVER)
    return provider(shell)


def append_terminal_enter(text: str, *, add_newline: bool) -> str:
    provider = require_provider(TERMINAL_APPEND_ENTER)
    return str(provider(text, add_newline=add_newline))
