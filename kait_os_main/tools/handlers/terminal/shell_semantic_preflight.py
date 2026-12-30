from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .shell_effect_classifier import classify_shell_execution
from .shell_args import normalize_shell_action_value
from .shell_validation import validate_shell_execution

_ALLOWED_ACTIONS = frozenset({"run", "run_and_wait"})

_SHELL_POLICY_EXECUTION_FIELDS = (
    "command",
    "script_text",
    "stdin_text",
    "script_language",
    "interpreter",
    "cwd",
    "working_directory",
    "env",
    "env_overlay",
    "inherit_env",
    "env_policy",
    "profile",
    "capture_path",
)
_FIXED_ACTION_BY_TOOL_NAME = {
    "bash": "run",
    "bash_executor": "run",
    "run_command": "run",
    "run_and_wait": "run_and_wait",
}
_SCRIPT_LANGUAGE_ALIASES = {
    "py": "python",
    "python3": "python",
    "powershell.exe": "powershell",
    "pwsh": "powershell",
    "pwsh.exe": "powershell",
    "ps": "powershell",
    "cmd": "batch",
    "bat": "batch",
    "cmd.exe": "batch",
    "shell": "sh",
}
_BASH_STDIN_HEREDOC_RE = re.compile(
    r"(?is)^\s*(?P<command>.+?\s-\s*)<<-?\s*(?P<quote>['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)\2\s*\r?\n(?P<body>.*?)(?:\r?\n)(?P=tag)\s*$"
)
_POWERSHELL_HERESTRING_PIPE_RE = re.compile(
    r"(?is)^\s*@(?P<quote>['\"])\s*\r?\n(?P<body>.*?)(?:\r?\n)(?P=quote)@\s*\|\s*(?P<command>.+?\s-\s*)$"
)


@dataclass(frozen=True)
class ShellExecutionPlan:
    command: str
    stdin_text: str | None
    stdin_encoding: str
    profile_hint: str | None
    env_overrides: dict[str, str]
    execution_language: str | None = None
    interpreter_reference: str | None = None
    interpreter_provenance: str | None = None
    script_file_text: str | None = None
    script_file_suffix: str | None = None


@dataclass(frozen=True)
class ShellSemanticPreflightResult:
    active: bool
    action: str
    tool_name: str
    plan: ShellExecutionPlan | None
    plan_error: dict[str, Any] | None
    shell_validation: dict[str, Any]
    shell_classification: dict[str, str]
    shell_ui: dict[str, Any]


def resolve_shell_semantic_action(tool_name: str, tool_args: dict[str, Any] | None) -> str | None:
    normalized_tool_name = str(tool_name or "").strip().lower()
    fixed_action = _FIXED_ACTION_BY_TOOL_NAME.get(normalized_tool_name)
    if fixed_action:
        return fixed_action
    if normalized_tool_name != "shell":
        return None
    if not isinstance(tool_args, dict):
        return "run"
    action_raw = tool_args.get("action")
    if action_raw is None:
        return "run"
    if not isinstance(action_raw, str):
        return None
    action = normalize_shell_action_value(action_raw) or ""
    if not action:
        return "run"
    if action in _ALLOWED_ACTIONS:
        return action
    return None


def build_shell_policy_input_projection(
    tool_name: str,
    tool_args: dict[str, Any] | None,
) -> dict[str, Any] | None:
    normalized_tool_name = str(tool_name or "").strip().lower()
    args = tool_args if isinstance(tool_args, dict) else {}
    action = resolve_shell_semantic_action(normalized_tool_name, args)
    if action not in _ALLOWED_ACTIONS:
        return None

    projection: dict[str, Any] = {
        "tool_name": normalized_tool_name,
        "action": action,
    }
    for field in _SHELL_POLICY_EXECUTION_FIELDS:
        projection[field] = args.get(field)
    return projection


def _validate_shell_policy_json_value(value: Any, *, path: str = "$") -> None:
    """Reject non-JSON policy values instead of hiding their type with ``str``."""

    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Shell policy input contains a non-finite number at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_shell_policy_json_value(item, path=f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"Shell policy input contains a non-string object key at {path}")
            _validate_shell_policy_json_value(item, path=f"{path}.{key}")
        return
    raise TypeError(
        f"Shell policy input contains non-JSON value type {type(value).__name__} at {path}"
    )


def build_shell_policy_input_fingerprint(
    tool_name: str,
    tool_args: dict[str, Any] | None,
) -> str | None:
    projection = build_shell_policy_input_projection(tool_name, tool_args)
    if projection is None:
        return None
    _validate_shell_policy_json_value(projection)
    serialized = json.dumps(
        projection,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _command_token(command: str, *, platform: str | None = None) -> str:
    text = str(command or "").strip()
    if not text:
        return ""
    posix = (platform or "").strip().lower() != "win32" if platform is not None else os.name != "nt"
    try:
        tokens = shlex.split(text, posix=posix)
    except ValueError:
        tokens = text.split()
    return str(tokens[0] if tokens else "").strip("\"'")


def _looks_like_python_command(command: str, *, platform: str) -> bool:
    token = _command_token(command, platform=platform).lower()
    base = Path(token).name.lower()
    return base in {"python", "python.exe", "python3", "python3.exe", "py", "py.exe"}


def _ensure_trailing_newline(text: str) -> str:
    if text.endswith(("\r", "\n")):
        return text
    return f"{text}\n"


def _normalize_script_language(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    normalized = raw_value.strip().lower()
    if not normalized:
        return None
    return _SCRIPT_LANGUAGE_ALIASES.get(normalized, normalized)


def _python_stdin_env_overrides(platform: str) -> dict[str, str]:
    if platform != "win32":
        return {}
    return {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }


def _format_script_interpreter(interpreter: str | None, *, platform: str) -> str | None:
    text = str(interpreter or "").strip()
    if not text:
        return None
    # A bare Python executable path is common for project venvs. Preserve
    # command-form overrides (e.g. `py -3`) and already quoted paths.
    if re.fullmatch(r"(?:[A-Za-z]:[\\/]|[./\\])[^\"'\r\n]*[\\/]python(?:[0-9.]*|w)(?:\.exe)?", text, re.I):
        if platform == "win32":
            return f'"{text}"'
        return shlex.quote(text)
    return text

def _build_script_stdin_command(
    *,
    script_language: str | None,
    interpreter: str | None,
    platform: str,
) -> tuple[str | None, str | None, dict[str, str], str | None]:
    normalized_language = _normalize_script_language(script_language)
    interpreter_text = _format_script_interpreter(interpreter, platform=platform)
    interpreter_token = _command_token(interpreter_text or "", platform=platform).lower()

    if interpreter_text:
        if normalized_language == "powershell" or interpreter_token in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
            command = (
                f"{interpreter_text} -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -"
                if platform == "win32"
                else f"{interpreter_text} -NoLogo -NoProfile -NonInteractive -Command -"
            )
            return command, "win_powershell" if platform == "win32" else None, {}, None
        if normalized_language in {"bash", "sh", "zsh"} or interpreter_token in {"bash", "sh", "zsh"}:
            return f"{interpreter_text} -s", "posix" if platform != "win32" else None, {}, None
        env_overrides = _python_stdin_env_overrides(platform) if (
            normalized_language == "python" or _looks_like_python_command(interpreter_text, platform=platform)
        ) else {}
        return f"{interpreter_text} -", "win_cmd" if platform == "win32" else None, env_overrides, None

    if normalized_language == "python":
        return "python -", "win_cmd" if platform == "win32" else None, _python_stdin_env_overrides(platform), None
    if normalized_language == "powershell":
        command = (
            "powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -"
            if platform == "win32"
            else "pwsh -NoLogo -NoProfile -NonInteractive -Command -"
        )
        return command, "win_powershell" if platform == "win32" else None, {}, None
    if normalized_language in {"bash", "sh", "zsh"}:
        if platform == "win32":
            return None, None, {}, (
                f"script_language={normalized_language} is unavailable on the Windows direct-command lane; "
                "provide an explicit interpreter path, use PowerShell/Python, or run through an explicitly configured WSL/Git Bash profile"
            )
        interpreter_name = "bash" if normalized_language == "bash" else normalized_language
        return f"{interpreter_name} -s", "posix", {}, None

    return None, None, {}, "script_language or interpreter is required when script_text is provided"


def _script_file_placeholder() -> str:
    return "__KAIT_SCRIPT_FILE_PATH__"


def _build_script_file_command(
    *,
    script_language: str | None,
    interpreter: str | None,
    platform: str,
) -> tuple[str | None, str | None, dict[str, str], str | None, str | None]:
    normalized_language = _normalize_script_language(script_language) or "python"
    interpreter_text = _format_script_interpreter(interpreter, platform=platform)
    placeholder = _script_file_placeholder()

    if interpreter_text:
        interpreter_token = _command_token(interpreter_text, platform=platform).lower()
        if normalized_language == "powershell" or interpreter_token in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
            command = (
                f'{interpreter_text} -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{placeholder}"'
                if platform == "win32"
                else f'{interpreter_text} -NoLogo -NoProfile -NonInteractive -File "{placeholder}"'
            )
            return command, "win_powershell" if platform == "win32" else None, {}, ".ps1", None
        if normalized_language in {"bash", "sh", "zsh"} or interpreter_token in {"bash", "sh", "zsh"}:
            return f'{interpreter_text} "{placeholder}"', "posix" if platform != "win32" else None, {}, ".sh", None
        env_overrides = _python_stdin_env_overrides(platform) if (
            normalized_language == "python" or _looks_like_python_command(interpreter_text, platform=platform)
        ) else {}
        suffix = ".py" if normalized_language == "python" or env_overrides else ".script"
        return f'{interpreter_text} "{placeholder}"', "win_cmd" if platform == "win32" else None, env_overrides, suffix, None

    if normalized_language == "python":
        return f'python "{placeholder}"', "win_cmd" if platform == "win32" else None, _python_stdin_env_overrides(platform), ".py", None
    if normalized_language == "powershell":
        command = (
            f'powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{placeholder}"'
            if platform == "win32"
            else f'pwsh -NoLogo -NoProfile -NonInteractive -File "{placeholder}"'
        )
        return command, "win_powershell" if platform == "win32" else None, {}, ".ps1", None
    if normalized_language in {"bash", "sh", "zsh"}:
        if platform == "win32":
            return None, None, {}, None, (
                f"script_language={normalized_language} is unavailable on the Windows direct-command lane; "
                "provide an explicit interpreter path, use PowerShell/Python, or run through an explicitly configured WSL/Git Bash profile"
            )
        interpreter_name = "bash" if normalized_language == "bash" else normalized_language
        return f'{interpreter_name} "{placeholder}"', "posix", {}, ".sh", None

    return None, None, {}, None, "script_language or interpreter is required when script_text is provided"


def _plan_error_payload(message: str, *, error_code: str, hint: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": message,
        "status": "error",
        "success": False,
        "error_code": error_code,
    }
    if hint:
        payload["hint"] = hint
    return payload


def plan_shell_execution_input(
    args: dict[str, Any],
    *,
    platform: str,
) -> tuple[ShellExecutionPlan | None, dict[str, Any] | None]:
    raw_command = args.get("command")
    raw_script_text = args.get("script_text")
    raw_stdin_text = args.get("stdin_text")
    raw_script_language = args.get("script_language")
    raw_interpreter = args.get("interpreter")

    for key, raw_value in (
        ("command", raw_command),
        ("script_text", raw_script_text),
        ("stdin_text", raw_stdin_text),
        ("script_language", raw_script_language),
        ("interpreter", raw_interpreter),
    ):
        if raw_value is not None and not isinstance(raw_value, str):
            return None, _plan_error_payload(
                f"Invalid {key}: must be a string",
                error_code="invalid_argument_type",
            )

    command = str(raw_command or "")
    script_text = str(raw_script_text or "")
    stdin_text = raw_stdin_text if isinstance(raw_stdin_text, str) else None
    script_language = raw_script_language if isinstance(raw_script_language, str) else None
    interpreter = raw_interpreter if isinstance(raw_interpreter, str) else None

    has_command = bool(command.strip())
    has_script_text = bool(script_text.strip())

    if has_command and has_script_text:
        return None, _plan_error_payload(
            "Provide exactly one of command or script_text",
            error_code="conflicting_execution_input",
            hint="Use command for direct shell execution, or script_text with script_language/interpreter for one-shot scripts.",
        )
    if not has_command and not has_script_text:
        return None, _plan_error_payload(
            "Command is required",
            error_code="missing_required_arguments",
        )
    if has_command and not has_script_text and any(
        bool(str(value or "").strip()) for value in (script_language, interpreter)
    ):
        return None, _plan_error_payload(
            "script_language and interpreter require script_text",
            error_code="conflicting_execution_input",
        )

    if has_script_text:
        if not any(bool(str(value or "").strip()) for value in (script_language, interpreter)):
            script_language = "python"
        if stdin_text is not None:
            planned_command, profile_hint, env_overrides, script_suffix, script_error = _build_script_file_command(
                script_language=script_language,
                interpreter=interpreter,
                platform=platform,
            )
            if script_error:
                return None, _plan_error_payload(
                    script_error,
                    error_code="interpreter_unavailable" if "unavailable" in script_error else "missing_script_interpreter",
                )
            assert planned_command is not None
            return ShellExecutionPlan(
                command=planned_command,
                stdin_text=stdin_text,
                stdin_encoding="utf-8",
                profile_hint=profile_hint,
                env_overrides=env_overrides,
                execution_language=_normalize_script_language(script_language),
                interpreter_reference=str(interpreter or "").strip() or "python",
                interpreter_provenance="explicit" if str(interpreter or "").strip() else "default_python",
                script_file_text=_ensure_trailing_newline(script_text),
                script_file_suffix=script_suffix,
            ), None

        planned_command, profile_hint, env_overrides, script_error = _build_script_stdin_command(
            script_language=script_language,
            interpreter=interpreter,
            platform=platform,
        )
        if script_error:
            return None, _plan_error_payload(
                script_error,
                error_code="interpreter_unavailable" if "unavailable" in script_error else "missing_script_interpreter",
            )
        assert planned_command is not None
        return ShellExecutionPlan(
            command=planned_command,
            stdin_text=_ensure_trailing_newline(script_text),
            stdin_encoding="utf-8",
            profile_hint=profile_hint,
            env_overrides=env_overrides,
            execution_language=_normalize_script_language(script_language),
            interpreter_reference=str(interpreter or "").strip() or "python",
            interpreter_provenance="explicit" if str(interpreter or "").strip() else "default_python",
        ), None

    assert has_command
    if stdin_text is not None:
        stripped_command = command.strip()
        is_python = _looks_like_python_command(stripped_command, platform=platform)
        return ShellExecutionPlan(
            command=stripped_command,
            stdin_text=stdin_text,
            stdin_encoding="utf-8",
            profile_hint="win_cmd" if platform == "win32" else None,
            env_overrides=_python_stdin_env_overrides(platform) if is_python else {},
            execution_language="python" if is_python else None,
            interpreter_reference=_command_token(stripped_command, platform=platform) if is_python else None,
            interpreter_provenance="command_token" if is_python else None,
        ), None

    heredoc_match = _BASH_STDIN_HEREDOC_RE.match(command)
    if heredoc_match:
        planned_command = str(heredoc_match.group("command") or "").strip()
        body = _ensure_trailing_newline(str(heredoc_match.group("body") or ""))
        is_python = _looks_like_python_command(planned_command, platform=platform)
        return ShellExecutionPlan(
            command=planned_command,
            stdin_text=body,
            stdin_encoding="utf-8",
            profile_hint="win_cmd" if platform == "win32" else None,
            env_overrides=_python_stdin_env_overrides(platform) if is_python else {},
            execution_language="python" if is_python else None,
            interpreter_reference=_command_token(planned_command, platform=platform) if is_python else None,
            interpreter_provenance="command_token" if is_python else None,
        ), None

    here_string_match = _POWERSHELL_HERESTRING_PIPE_RE.match(command)
    if here_string_match:
        planned_command = str(here_string_match.group("command") or "").strip()
        body = _ensure_trailing_newline(str(here_string_match.group("body") or ""))
        is_python = _looks_like_python_command(planned_command, platform=platform)
        return ShellExecutionPlan(
            command=planned_command,
            stdin_text=body,
            stdin_encoding="utf-8",
            profile_hint="win_cmd" if platform == "win32" else None,
            env_overrides=_python_stdin_env_overrides(platform) if is_python else {},
            execution_language="python" if is_python else None,
            interpreter_reference=_command_token(planned_command, platform=platform) if is_python else None,
            interpreter_provenance="command_token" if is_python else None,
        ), None

    stripped_command = command.strip()
    is_python = _looks_like_python_command(stripped_command, platform=platform)
    return ShellExecutionPlan(
        command=stripped_command,
        stdin_text=None,
        stdin_encoding="utf-8",
        profile_hint=None,
        env_overrides=_python_stdin_env_overrides(platform) if is_python else {},
        execution_language="python" if is_python else None,
        interpreter_reference=_command_token(stripped_command, platform=platform) if is_python else None,
        interpreter_provenance="command_token" if is_python else None,
    ), None


def build_shell_ui_context(shell_classification: dict[str, str] | None) -> dict[str, Any]:
    ui_class = str((shell_classification or {}).get("ui_class") or "generic_terminal_output").strip() or "generic_terminal_output"
    if ui_class in {"search_output", "read_output", "list_output"}:
        return {
            "ui_class": ui_class,
            "default_presentation": "collapsed",
            "success_label": "Done",
            "approval_mode": "generic_shell",
            "needs_diff_preview": False,
        }
    if ui_class == "silent_success":
        return {
            "ui_class": ui_class,
            "default_presentation": "inline_status",
            "success_label": "Done",
            "approval_mode": "generic_shell",
            "needs_diff_preview": False,
        }
    if ui_class == "diff_preview":
        return {
            "ui_class": ui_class,
            "default_presentation": "expanded",
            "success_label": "Updated",
            "approval_mode": "file_diff_semantic",
            "needs_diff_preview": True,
        }
    if ui_class == "process_status":
        return {
            "ui_class": ui_class,
            "default_presentation": "inline_status",
            "success_label": "Done",
            "approval_mode": "generic_shell",
            "needs_diff_preview": False,
        }
    return {
        "ui_class": ui_class,
        "default_presentation": "expanded",
        "success_label": "Done",
        "approval_mode": "generic_shell",
        "needs_diff_preview": False,
    }


def analyze_shell_execution_input(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    platform: str,
) -> ShellSemanticPreflightResult:
    normalized_tool_name = str(tool_name or "").strip().lower() or "shell"
    action = resolve_shell_semantic_action(normalized_tool_name, tool_args)
    default_classification = classify_shell_execution(
        "",
        action="run",
        tool_name=normalized_tool_name,
        args=tool_args,
    ).to_dict()
    default_validation = {"decision": "pass", "findings": []}
    default_ui = build_shell_ui_context(default_classification)

    if action is None:
        return ShellSemanticPreflightResult(
            active=False,
            action="",
            tool_name=normalized_tool_name,
            plan=None,
            plan_error=None,
            shell_validation=default_validation,
            shell_classification=default_classification,
            shell_ui=default_ui,
        )

    plan, plan_error = plan_shell_execution_input(tool_args, platform=platform)
    if plan_error is not None or plan is None:
        return ShellSemanticPreflightResult(
            active=True,
            action=action,
            tool_name=normalized_tool_name,
            plan=None,
            plan_error=plan_error,
            shell_validation=default_validation,
            shell_classification=default_classification,
            shell_ui=default_ui,
        )

    shell_validation = validate_shell_execution(
        plan.command,
        action=action,
        tool_name=normalized_tool_name,
        args=tool_args,
    ).to_dict()
    shell_classification = classify_shell_execution(
        plan.command,
        action=action,
        tool_name=normalized_tool_name,
        args=tool_args,
    ).to_dict()
    shell_ui = build_shell_ui_context(shell_classification)
    return ShellSemanticPreflightResult(
        active=True,
        action=action,
        tool_name=normalized_tool_name,
        plan=plan,
        plan_error=None,
        shell_validation=shell_validation,
        shell_classification=shell_classification,
        shell_ui=shell_ui,
    )
