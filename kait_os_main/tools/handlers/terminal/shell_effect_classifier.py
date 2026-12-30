from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from .shell_command_parsing import normalize_command_name, tokenize_command

_ALLOWED_ACTIONS = frozenset({"run", "run_and_wait"})
_ALLOWED_TOOL_NAMES = frozenset({"shell", "bash", "bash_executor", "run_command", "run_and_wait"})
_SEARCH_COMMANDS = frozenset({"grep", "rg", "ag", "ack", "find"})
_READ_COMMANDS = frozenset({"cat", "head", "tail", "jq", "awk"})
_LIST_COMMANDS = frozenset({"ls", "tree", "du"})
_MOVE_COPY_COMMANDS = frozenset({"mv", "cp"})
_CREATE_COMMANDS = frozenset({"mkdir", "touch"})
_DELETE_COMMANDS = frozenset({"rm", "rmdir"})
_KILL_COMMANDS = frozenset({"kill"})

_READ_ONLY_EFFECT_CLASSES = frozenset({"read", "search", "list"})

# This backend runs on Windows: an agent's ordinary inspection commands are
# PowerShell cmdlets and their aliases, and repository inspection runs through
# git. Knowing only coreutils classified every one of those as "unknown", which
# the permission service cannot allow and restart recovery cannot admit, so the
# classifier has to know the shell it actually governs. Entries are lowercase
# because normalize_command_name lowercases and PowerShell is case-insensitive.
_POWERSHELL_READ_COMMANDS = frozenset(
    {
        "get-content",
        "gc",
        "type",
        "more",
        "get-item",
        "get-itemproperty",
        "get-filehash",
        "get-acl",
        "get-location",
        "get-date",
        "get-variable",
        "get-module",
        "get-history",
        "get-help",
        "get-command",
        "get-process",
        "get-service",
        "test-path",
        "resolve-path",
        "convertfrom-json",
        "compare-object",
        "join-path",
        "split-path",
        "select-object",
        "sort-object",
        "where-object",
        "measure-object",
        "group-object",
        "format-table",
        "format-list",
        "format-wide",
        "out-string",
        "get-unique",
    }
)
_POWERSHELL_SEARCH_COMMANDS = frozenset({"select-string", "sls", "findstr"})
_POWERSHELL_LIST_COMMANDS = frozenset({"get-childitem", "gci", "dir"})
# Producing console output has no durable effect, so a header line in front of a
# real read must not turn the whole command into an unknown one.
_OUTPUT_ONLY_COMMANDS = frozenset(
    {"write-output", "write-host", "echo", "printf", "write-verbose", "write-warning"}
)

_GIT_READ_SUBCOMMANDS = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "rev-parse",
        "rev-list",
        "ls-files",
        "ls-tree",
        "blame",
        "describe",
        "shortlog",
        "cat-file",
        "reflog",
        "whatchanged",
        "diff-tree",
        "diff-index",
        "diff-files",
        "name-rev",
        "merge-base",
        "grep",
        "count-objects",
        "check-ignore",
        "for-each-ref",
        "show-ref",
        "var",
        "version",
        "help",
    }
)
# Read-only only in their listing form: the same subcommand adds, deletes, moves
# or reconfigures when it carries a positional argument.
_GIT_CONDITIONAL_READ_SUBCOMMANDS = frozenset(
    {"branch", "tag", "remote", "config", "stash", "worktree", "submodule", "notes", "bisect"}
)
_GIT_LISTING_FLAGS = frozenset(
    {
        "list",
        "--list",
        "-l",
        "get",
        "--get",
        "--get-all",
        "--get-regexp",
        "show",
        "--show",
        "status",
        "summary",
        "log",
        "-v",
        "--verbose",
    }
)
_GIT_DESTRUCTIVE_FLAGS = frozenset(
    {
        "-d",
        "-D",
        "-m",
        "-M",
        "-f",
        "--force",
        "--delete",
        "--move",
        "--rename",
        "--set-url",
        "--unset",
        "--add",
        "add",
        "remove",
        "rename",
        "set-url",
        "prune",
        "drop",
        "clear",
        "pop",
        "apply",
        "save",
        "push",
        "create",
        "update",
        "init",
        "deinit",
    }
)
_GIT_GLOBAL_OPTION_WITH_VALUE = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
)
_ASSIGNMENT_PATTERN = re.compile(r"^\$?(?:env:)?[A-Za-z_][A-Za-z0-9_:]*\s*=(?!=)")


@dataclass(frozen=True)
class ShellEffectClassification:
    effect_class: str
    risk_class: str
    ui_class: str
    filesystem_effect: str
    process_effect: str
    network_effect: str
    scope_confidence: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _unknown_classification() -> ShellEffectClassification:
    return ShellEffectClassification(
        effect_class="unknown",
        risk_class="review",
        ui_class="generic_terminal_output",
        filesystem_effect="unknown",
        process_effect="unknown",
        network_effect="unknown",
        scope_confidence="low",
    )


def _read_only_classification(effect_class: str, ui_class: str) -> ShellEffectClassification:
    return ShellEffectClassification(
        effect_class=effect_class,
        risk_class="safe",
        ui_class=ui_class,
        filesystem_effect="read",
        process_effect="none",
        network_effect="none",
        scope_confidence="high",
    )


def _no_op_classification() -> ShellEffectClassification:
    """Console output or a variable assignment: nothing durable happens."""
    return ShellEffectClassification(
        effect_class="read",
        risk_class="safe",
        ui_class="generic_terminal_output",
        filesystem_effect="none",
        process_effect="none",
        network_effect="none",
        scope_confidence="high",
    )


def _unwrap_shell_wrapper(tokens: list[str]) -> str | None:
    if not tokens:
        return None

    command_name = normalize_command_name(tokens[0])
    if command_name == "cmd" and len(tokens) >= 3 and str(tokens[1]).strip().lower() in {"/c", "/k"}:
        return " ".join(str(token) for token in tokens[2:]).strip() or None

    if command_name in {"powershell", "pwsh", "bash", "sh", "zsh"}:
        for index, token in enumerate(tokens[1:], start=1):
            normalized = str(token).strip().lower()
            if normalized in {"-c", "-command", "/c"} and index + 1 < len(tokens):
                return " ".join(str(part) for part in tokens[index + 1 :]).strip() or None

    return None


def _split_command_segments(command: str) -> list[str]:
    """Split a compound command on top-level separators, respecting quotes.

    A pipeline or sequence is only as safe as its most effect-bearing part, so
    callers classify every segment instead of guessing at the whole string.
    """
    text = str(command or "")
    segments: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    index = 0
    length = len(text)

    while index < length:
        char = text[index]
        if escaped:
            current.append(char)
            escaped = False
            index += 1
            continue
        if char == "\\" and not in_single:
            current.append(char)
            escaped = True
            index += 1
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            current.append(char)
            index += 1
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            current.append(char)
            index += 1
            continue
        if in_single or in_double:
            current.append(char)
            index += 1
            continue
        if char in {";", "\n"}:
            segments.append("".join(current))
            current = []
            index += 1
            continue
        if char == "|":
            segments.append("".join(current))
            current = []
            index += 1
            if index < length and text[index] == "|":
                index += 1
            continue
        if char == "&":
            previous = text[index - 1] if index > 0 else ""
            if previous == ">":
                # ``2>&1`` merges streams; it separates nothing.
                current.append(char)
                index += 1
                continue
            segments.append("".join(current))
            current = []
            index += 1
            if index < length and text[index] == "&":
                index += 1
            continue
        current.append(char)
        index += 1

    segments.append("".join(current))
    return [segment.strip() for segment in segments if segment.strip()]


def _has_file_redirection(command: str) -> bool:
    """True when the command writes through a redirect, which no read is.

    ``2>&1`` merges streams and writes nothing, so only a redirect that is not
    part of a stream merge counts.
    """
    text = str(command or "")
    in_single = False
    in_double = False
    escaped = False
    length = len(text)

    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\" and not in_single:
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if in_single or in_double:
            continue
        if char != ">":
            continue
        previous = text[index - 1] if index > 0 else ""
        following = text[index + 1] if index + 1 < length else ""
        if following == "&" and (previous.isdigit() or previous == "*"):
            continue
        return True

    return False


def _has_script_block(command: str) -> bool:
    """True when a script block or subexpression could hide an effect.

    ``ForEach-Object { Remove-Item $_ }`` is one token sequence whose visible
    command name is a filter, so anything carrying an inline block fails closed
    instead of being read as observation-only.
    """
    text = str(command or "")
    in_single = False
    in_double = False
    escaped = False
    length = len(text)

    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\" and not in_single:
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if in_single or in_double:
            continue
        if char == "{":
            return True
        if char == "$" and index + 1 < length and text[index + 1] == "(":
            return True

    return False


def _is_variable_assignment(token: str) -> bool:
    return bool(_ASSIGNMENT_PATTERN.match(str(token or "").strip()))


def _strip_assignment_prefix(tokens: list[str]) -> list[str]:
    remaining = list(tokens)
    while remaining:
        if _is_variable_assignment(remaining[0]):
            remaining = remaining[1:]
            continue
        # shlex splits ``$x = value`` into three tokens because of the spaces,
        # so the assignment form arrives split and must be dropped as a pair.
        if (
            len(remaining) >= 3
            and str(remaining[0]).strip().startswith("$")
            and str(remaining[1]).strip() == "="
        ):
            remaining = remaining[2:]
            continue
        break
    return remaining


def _git_subcommand_index(tokens: list[str]) -> int | None:
    index = 1
    length = len(tokens)
    while index < length:
        token = str(tokens[index] or "").strip()
        if token.startswith("-"):
            index += 2 if token in _GIT_GLOBAL_OPTION_WITH_VALUE else 1
            continue
        return index
    return None


def _classify_git(tokens: list[str]) -> ShellEffectClassification:
    index = _git_subcommand_index(tokens)
    if index is None:
        return _unknown_classification()

    subcommand = str(tokens[index] or "").strip().lower()
    rest = [str(token) for token in tokens[index + 1 :]]
    if any(token.strip().lower() in _GIT_DESTRUCTIVE_FLAGS for token in rest):
        return _unknown_classification()

    if subcommand in _GIT_READ_SUBCOMMANDS:
        return _read_only_classification("read", "read_output")
    if subcommand not in _GIT_CONDITIONAL_READ_SUBCOMMANDS:
        return _unknown_classification()

    positionals = [token for token in rest if not token.startswith("-")]
    if subcommand == "config":
        # `git config key` reads; `git config key value` writes.
        return (
            _read_only_classification("read", "read_output")
            if len(positionals) <= 1
            else _unknown_classification()
        )
    if subcommand in {"branch", "tag", "remote"}:
        # Bare form lists; any positional creates, deletes or reconfigures.
        return (
            _read_only_classification("list", "list_output")
            if not positionals
            else _unknown_classification()
        )
    if subcommand == "submodule":
        return (
            _read_only_classification("list", "list_output")
            if not positionals or positionals[0].strip().lower() in _GIT_LISTING_FLAGS
            else _unknown_classification()
        )
    return (
        _read_only_classification("list", "list_output")
        if positionals and positionals[0].strip().lower() in _GIT_LISTING_FLAGS
        else _unknown_classification()
    )


def _is_sed_in_place(tokens: list[str]) -> bool:
    for token in tokens[1:]:
        normalized = str(token or "").strip().lower()
        if normalized == "-i" or normalized.startswith("-i") or normalized == "--in-place":
            return True
    return False


def _classify_simple_command(command_name: str, tokens: list[str]) -> ShellEffectClassification:
    if command_name in _SEARCH_COMMANDS:
        return ShellEffectClassification(
            effect_class="search",
            risk_class="safe",
            ui_class="search_output",
            filesystem_effect="read",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _READ_COMMANDS:
        return ShellEffectClassification(
            effect_class="read",
            risk_class="safe",
            ui_class="read_output",
            filesystem_effect="read",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _LIST_COMMANDS:
        return ShellEffectClassification(
            effect_class="list",
            risk_class="safe",
            ui_class="list_output",
            filesystem_effect="read",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name == "sed" and _is_sed_in_place(tokens):
        return ShellEffectClassification(
            effect_class="edit_in_place",
            risk_class="review",
            ui_class="diff_preview",
            filesystem_effect="overwrite",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _DELETE_COMMANDS:
        return ShellEffectClassification(
            effect_class="delete_fs",
            risk_class="destructive",
            ui_class="silent_success",
            filesystem_effect="delete",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _MOVE_COPY_COMMANDS:
        return ShellEffectClassification(
            effect_class="move_copy_fs",
            risk_class="review",
            ui_class="silent_success",
            filesystem_effect="write",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _CREATE_COMMANDS:
        return ShellEffectClassification(
            effect_class="create_fs",
            risk_class="review",
            ui_class="silent_success",
            filesystem_effect="write",
            process_effect="none",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _KILL_COMMANDS:
        return ShellEffectClassification(
            effect_class="process_control",
            risk_class="high",
            ui_class="process_status",
            filesystem_effect="none",
            process_effect="signal",
            network_effect="none",
            scope_confidence="high",
        )

    if command_name in _POWERSHELL_SEARCH_COMMANDS:
        return _read_only_classification("search", "search_output")

    if command_name in _POWERSHELL_LIST_COMMANDS:
        return _read_only_classification("list", "list_output")

    if command_name in _POWERSHELL_READ_COMMANDS:
        return _read_only_classification("read", "read_output")

    if command_name in _OUTPUT_ONLY_COMMANDS:
        return _no_op_classification()

    if command_name == "git":
        return _classify_git(tokens)

    return _unknown_classification()


def classify_shell_execution(
    command: str,
    *,
    action: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> ShellEffectClassification:
    normalized_action = str(action or "").strip().lower()
    normalized_tool_name = str(tool_name or "").strip().lower()
    if normalized_action not in _ALLOWED_ACTIONS:
        return _unknown_classification()
    if normalized_tool_name and normalized_tool_name not in _ALLOWED_TOOL_NAMES:
        return _unknown_classification()

    if isinstance(args, dict):
        script_text = args.get("script_text")
        if isinstance(script_text, str) and script_text.strip():
            return _unknown_classification()

    text = str(command or "").strip()
    if not text:
        return _unknown_classification()

    # Both of these can hide an effect behind a read-looking command name, so
    # they fail closed before any segment is classified.
    if _has_script_block(text) or _has_file_redirection(text):
        return _unknown_classification()

    classifications: list[ShellEffectClassification] = []
    for segment in _split_command_segments(text):
        segment_tokens = tokenize_command(segment)
        if segment_tokens and str(segment_tokens[0]).strip() == "&":
            segment_tokens = segment_tokens[1:]
        segment_tokens = _strip_assignment_prefix(segment_tokens)
        if not segment_tokens:
            classifications.append(_no_op_classification())
            continue

        wrapped_command = _unwrap_shell_wrapper(segment_tokens)
        if wrapped_command:
            classifications.append(
                classify_shell_execution(
                    wrapped_command,
                    action=normalized_action,
                    tool_name=normalized_tool_name or "shell",
                    args=None,
                )
            )
            continue

        command_name = normalize_command_name(segment_tokens[0])
        if not command_name:
            return _unknown_classification()
        classifications.append(_classify_simple_command(command_name, segment_tokens))

    if not classifications:
        return _unknown_classification()

    # A pipeline is only as safe as its most effect-bearing segment.
    for classification in classifications:
        if classification.effect_class not in _READ_ONLY_EFFECT_CLASSES:
            return classification
    return classifications[-1]
