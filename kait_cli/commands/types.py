from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class SlashCommandResult:
    message: str = ""
    exit_cli: bool = False


@dataclass(frozen=True)
class ParsedSlashCommand:
    name: str
    args: list[str]


SlashCommandHandler = Callable[[list[str]], Awaitable[SlashCommandResult]]


@dataclass(frozen=True)
class SlashCommandDefinition:
    name: str
    summary: str
    usage: str
    execute: SlashCommandHandler
    aliases: tuple[str, ...] = ()
