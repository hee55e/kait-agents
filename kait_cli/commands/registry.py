from __future__ import annotations

from dataclasses import dataclass

from .types import SlashCommandDefinition, SlashCommandHandler, SlashCommandResult

HELP_COMMAND_NAME = "help"
HELP_COMMAND_ALIASES = ("?",)


async def _noop(_: list[str]) -> SlashCommandResult:
    return SlashCommandResult()


@dataclass(frozen=True)
class CommandCallbacks:
    login: SlashCommandHandler
    ai: SlashCommandHandler
    resume: SlashCommandHandler
    session: SlashCommandHandler
    raw: SlashCommandHandler
    clear: SlashCommandHandler
    exit_cli: SlashCommandHandler


def create_default_registry(callbacks: CommandCallbacks) -> tuple[SlashCommandDefinition, ...]:
    return (
        SlashCommandDefinition(
            name=HELP_COMMAND_NAME,
            aliases=HELP_COMMAND_ALIASES,
            summary="사용 가능한 명령을 출력",
            usage="/help [command]",
            execute=_noop,
        ),
        SlashCommandDefinition(
            name="login",
            aliases=("auth",),
            summary="브라우저 로그인 또는 토큰 인증",
            usage="/login [account|token|logout]",
            execute=callbacks.login,
        ),
        SlashCommandDefinition(
            name="ai",
            aliases=("agent",),
            summary="AI 목록/선택/현재 상태 관리",
            usage="/ai [list|show|use <id|index|name>]",
            execute=callbacks.ai,
        ),
        SlashCommandDefinition(
            name="resume",
            aliases=("r", "history"),
            summary="세션 목록 조회/복원(히스토리 포함)",
            usage="/resume [list|show|new|use <id|index|name>]",
            execute=callbacks.resume,
        ),
        SlashCommandDefinition(
            name="session",
            aliases=("s",),
            summary="대화 세션 상태 관리",
            usage="/session [show|new|set <uuid>]",
            execute=callbacks.session,
        ),
        SlashCommandDefinition(
            name="raw",
            aliases=("events",),
            summary="raw SSE 이벤트 출력 on/off",
            usage="/raw [on|off|toggle|show]",
            execute=callbacks.raw,
        ),
        SlashCommandDefinition(
            name="clear",
            aliases=("reset",),
            summary="현재 세션 초기화",
            usage="/clear",
            execute=callbacks.clear,
        ),
        SlashCommandDefinition(
            name="exit",
            aliases=("quit", "q"),
            summary="CLI 종료",
            usage="/exit",
            execute=callbacks.exit_cli,
        ),
    )
