from __future__ import annotations

from collections.abc import Sequence

from .registry import HELP_COMMAND_ALIASES, HELP_COMMAND_NAME
from .types import ParsedSlashCommand, SlashCommandDefinition, SlashCommandResult

_NORMALIZED_HELP_NAMES = {HELP_COMMAND_NAME, *HELP_COMMAND_ALIASES}


def _normalize_command_name(value: str) -> str:
    return value.strip().lower()


def parse_slash_command(input_text: str) -> ParsedSlashCommand | None:
    trimmed = input_text.strip()
    if not trimmed.startswith("/"):
        return None

    raw = trimmed[1:].strip()
    if not raw:
        return None

    parts = raw.split()
    return ParsedSlashCommand(
        name=_normalize_command_name(parts[0]),
        args=parts[1:],
    )


def _matches_command(command: SlashCommandDefinition, normalized_name: str) -> bool:
    if command.name == normalized_name:
        return True
    return any(_normalize_command_name(alias) == normalized_name for alias in command.aliases)


def _resolve_command(
    normalized_name: str,
    registry: Sequence[SlashCommandDefinition],
) -> SlashCommandDefinition | None:
    for command in registry:
        if _matches_command(command, normalized_name):
            return command
    return None


def _format_command_list_line(command: SlashCommandDefinition) -> str:
    return f"- `{command.usage}` - {command.summary}"


def _format_command_aliases(command: SlashCommandDefinition) -> str | None:
    if not command.aliases:
        return None
    aliases = ", ".join(f"`/{alias}`" for alias in command.aliases)
    return f"- Aliases: {aliases}"


def _build_help_message(
    registry: Sequence[SlashCommandDefinition],
    target_name: str | None = None,
) -> str:
    normalized_target = _normalize_command_name(target_name or "")
    if normalized_target:
        target = _resolve_command(normalized_target, registry)
        if target is None:
            return f"Unknown command: /{normalized_target}\nTry `/help` to see all commands."

        details: list[str] = [f"**{target.usage}**", f"- {target.summary}"]
        alias_line = _format_command_aliases(target)
        if alias_line:
            details.append(alias_line)
        return "\n".join(details)

    lines = [
        "**Available commands**",
        *(_format_command_list_line(command) for command in registry),
        "",
        "Tip: use `/help <command>` for details.",
    ]
    return "\n".join(lines)


def get_slash_command_registry(
    registry: Sequence[SlashCommandDefinition],
) -> Sequence[SlashCommandDefinition]:
    return registry


def build_palette_command_input(
    selection: str,
    registry: Sequence[SlashCommandDefinition],
) -> tuple[str | None, str | None]:
    """슬래시 팔레트 입력을 실제 명령 문자열로 정규화한다."""
    trimmed = selection.strip()
    if not trimmed:
        return None, "명령 선택을 취소했습니다."
    if trimmed == "/":
        return None, "명령을 선택하세요."

    if trimmed.startswith("/"):
        return trimmed, None

    parts = trimmed.split(maxsplit=1)
    first = parts[0]
    tail = parts[1].strip() if len(parts) > 1 else ""

    if first.isdigit():
        index = int(first)
        if index < 1 or index > len(registry):
            return None, f"유효한 번호가 아닙니다: {first}"
        command_name = registry[index - 1].name
        if tail:
            return f"/{command_name} {tail}", None
        return f"/{command_name}", None

    return f"/{trimmed}", None


async def process_slash_command(
    command_input: str,
    registry: Sequence[SlashCommandDefinition],
) -> SlashCommandResult:
    parsed = parse_slash_command(command_input)
    if parsed is None:
        return SlashCommandResult(message="Invalid command format. Use `/help`.")

    if parsed.name in _NORMALIZED_HELP_NAMES:
        target_name = parsed.args[0] if parsed.args else None
        return SlashCommandResult(message=_build_help_message(registry, target_name=target_name))

    command = _resolve_command(parsed.name, registry)
    if command is None:
        return SlashCommandResult(
            message=f"Unknown command: /{parsed.name}\nTry `/help` to see available commands.",
        )

    return await command.execute(parsed.args)
