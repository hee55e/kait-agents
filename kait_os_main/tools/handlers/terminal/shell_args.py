from __future__ import annotations

from typing import Any

SHELL_CANONICAL_ACTIONS = frozenset({"info", "run", "run_and_wait", "status", "logs", "input", "kill"})
SHELL_ACTION_ALIASES = {
    "run_command": "run",
    "execute_command": "run",
    "exec_command": "run",
    "command_run": "run",
    "run_and_wait_command": "run_and_wait",
    "command_status": "status",
    "status_command": "status",
    "read_terminal": "logs",
    "read_command_logs": "logs",
    "command_logs": "logs",
    "send_command_input": "input",
    "write_stdin": "input",
    "stdin": "input",
    "kill_command": "kill",
    "terminate_command": "kill",
}
_COMMAND_TEXT_MARKERS = frozenset((" ", "\t", "\r", "\n", "\\", "/", "'", '"', "|", "&", ";", "<", ">", "(", ")"))
_EXECUTABLE_SUFFIXES = (".bat", ".cmd", ".com", ".exe", ".ps1", ".py", ".sh")


def _is_missing_text(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _looks_like_legacy_command_text(value: str) -> bool:
    """Return True only for action values that are visibly command text.

    A bare single token is ambiguous between a misspelled shell action and a
    command name. Keep that case in the canonical action validator so callers
    get a structured unknown_action error instead of accidentally spawning a
    process.
    """
    command_text = value.strip()
    if any(marker in command_text for marker in _COMMAND_TEXT_MARKERS):
        return True
    lower_text = command_text.lower()
    return any(lower_text.endswith(suffix) for suffix in _EXECUTABLE_SUFFIXES)


def normalize_shell_action_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    normalized = normalized.replace("-", "_").replace(" ", "_")
    while "__" in normalized:
        normalized = normalized.replace("__", "_")
    if normalized in SHELL_CANONICAL_ACTIONS:
        return normalized
    return SHELL_ACTION_ALIASES.get(normalized)


def normalize_shell_action_command_args(
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Normalize legacy shell payloads where ``action`` accidentally contains the command.

    Canonical shell calls use ``action`` only for the operation enum and ``command`` for
    the command text, for example ``{"action": "run", "command": "git status"}``.
    Older/LLM-produced payloads may arrive as ``{"action": "git status"}``.

    This helper is intentionally narrow:
    - only applies to the unified ``shell`` tool;
    - only applies when ``action`` is not a canonical action;
    - only applies when ``action`` visibly contains command text;
    - only applies when no explicit ``command``/``script_text`` exists;
    - does not reinterpret stateful ``command_id`` operations.
    """
    if str(tool_name or "").strip().lower() != "shell":
        return args
    if not isinstance(args, dict):
        return args

    action_raw = args.get("action")
    if not isinstance(action_raw, str):
        return args

    action_text = action_raw.strip()
    if not action_text:
        return args
    canonical_action = normalize_shell_action_value(action_text)
    if canonical_action:
        if canonical_action == action_text.lower():
            return args
        normalized = dict(args)
        normalized["action"] = canonical_action
        return normalized
    if not _looks_like_legacy_command_text(action_text):
        return args
    if not _is_missing_text(args.get("command")) or not _is_missing_text(args.get("script_text")):
        return args
    if not _is_missing_text(args.get("command_id")):
        return args

    normalized = dict(args)
    normalized["action"] = "run"
    normalized["command"] = action_text
    return normalized
