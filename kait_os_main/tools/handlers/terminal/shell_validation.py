from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any

from .shell_command_parsing import normalize_command_name, tokenize_command

_ALLOWED_ACTIONS = frozenset({"run", "run_and_wait"})
_ALLOWED_TOOL_NAMES = frozenset({"shell", "bash", "bash_executor", "run_command", "run_and_wait"})
_DECISION_PRIORITY = {"pass": 0, "require_approval": 1, "deny": 2}
_MAX_COMPOUND_SEPARATORS = 24
_LEADING_OPERATOR_FRAGMENTS = ("&&", "||", "|", ";")
_ENV_REFERENCE_RE = re.compile(
    r"\$(?:BASH_ENV|ENV|CDPATH|IFS)\b|\$\{(?:BASH_ENV|ENV|CDPATH|IFS)\}",
    re.IGNORECASE,
)
_LD_PRELOAD_RE = re.compile(r"\bLD_PRELOAD\b", re.IGNORECASE)
_URL_OPEN_TARGET_RE = re.compile(r"(?i)^(?:https?|file)://")
_DETACHED_GUI_LAUNCH_COMMANDS = frozenset(
    {
        "explorer",
        "ii",
        "invoke-item",
        "open",
        "saps",
        "start",
        "start-process",
        "xdg-open",
    }
)
_BROWSER_SURFACE_COMMANDS = frozenset(
    {
        "brave",
        "brave-browser",
        "chrome",
        "chromium",
        "chromium-browser",
        "firefox",
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "msedge",
        "opera",
        "safari",
    }
)
_GUI_SURFACE_COMMANDS = frozenset(
    {
        "calc",
        "docker desktop",
        "mspaint",
        "notepad",
        "write",
    }
)
_SHELL_CALL_PREFIXES = frozenset({"&", "command", "exec", "nohup", "setsid"})
_PYTHON_COMMANDS = frozenset({"py", "python", "python3"})
_WINDOWS_URL_HANDLER_COMMANDS = frozenset({"rundll32"})
_DETACHED_GUI_TARGET_HINTS = (
    "http://",
    "https://",
    "file://",
    ".html",
    ".htm",
    "msedge",
    "chrome",
    "firefox",
    "safari",
    "iexplore",
    "brave",
    "chromium",
    "opera",
    "notepad",
    "mspaint",
    "write",
    "calc",
    "docker desktop",
)
_PROCESS_LAUNCH_COMMANDS = frozenset({"saps", "start", "start-process"})
_KAIT_LIFECYCLE_SCRIPT_RE = re.compile(
    r"(?i)(?:^|[\\/\s\"'])"
    r"(?P<script>(?:restart|stop|start)-kait\.ps1)"
    r"(?=$|[\s\"'])"
)
_LIFECYCLE_SCRIPT_TOKEN_RE = re.compile(r"(?i)(?P<script>(?:restart|stop|start)-kait\.ps1)$")
_LIFECYCLE_SHELL_WRAPPERS = frozenset({"powershell", "pwsh", "cmd", "bash", "sh", "zsh"})
_LIFECYCLE_WRAPPER_TARGET_FLAGS = frozenset({"-file", "-f", "-command", "-c", "-lc", "/c", "/k"})
_KAIT_AI_SAFE_LIFECYCLE_PREVIEW_SWITCHES = frozenset({"-whatif", "-dryrun", "--dry-run"})

_PRIVILEGE_COMMAND_PREFIXES = frozenset({"doas", "sudo"})
_FORK_BOMB_RE = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")
_RAW_DEVICE_REDIRECT_RE = re.compile(r"(?:^|[^>])>\s*/dev/sda(?:\s|$)", re.IGNORECASE)

_RAW_DEVICE_TARGET_RE = re.compile(
    r"^(?:/dev/(?:sd[a-z]\d*|hd[a-z]\d*|vd[a-z]\d*|xvd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|mmcblk\d+(?:p\d+)?)|\\+[.?]\\?physicaldrive\d+)$",
    re.IGNORECASE,
)



@dataclass(frozen=True)
class ShellValidationFinding:
    code: str
    decision: str
    layer: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class ShellValidationResult:
    decision: str
    findings: tuple[ShellValidationFinding, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "findings": [item.to_dict() for item in self.findings],
        }


def _pass_result() -> ShellValidationResult:
    return ShellValidationResult(decision="pass", findings=())


def _merge_decision(findings: tuple[ShellValidationFinding, ...]) -> str:
    highest = "pass"
    highest_priority = _DECISION_PRIORITY[highest]
    for finding in findings:
        priority = _DECISION_PRIORITY.get(finding.decision, 0)
        if priority > highest_priority:
            highest = finding.decision
            highest_priority = priority
    return highest


def _strip_matching_outer_quotes(text: str) -> str:
    stripped = str(text or "").strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        return stripped[1:-1].strip()
    return stripped


def _unwrap_shell_wrapper(command: str) -> str | None:
    tokens = tokenize_command(command)
    if not tokens:
        return None

    command_name = normalize_command_name(tokens[0])
    if command_name == "cmd" and len(tokens) >= 3 and str(tokens[1]).strip().lower() in {"/c", "/k"}:
        return _strip_matching_outer_quotes(" ".join(str(token) for token in tokens[2:])) or None

    if command_name in {"powershell", "pwsh", "bash", "sh", "zsh"}:
        for index, token in enumerate(tokens[1:], start=1):
            normalized = str(token).strip().lower()
            if normalized in {"-c", "-lc", "-command", "/c"} and index + 1 < len(tokens):
                return _strip_matching_outer_quotes(" ".join(str(part) for part in tokens[index + 1 :])) or None

    return None


def _lifecycle_script_for_executable_token(token: str) -> str | None:
    """Return the lifecycle script name when ``token`` is the program being run.

    The tokenizer consumes path separators as escapes, so an invocation arrives as a
    single token such as ``.scriptsStart-KAIT.ps1``. Matching the trailing script name
    keeps a real invocation detectable while a search pattern that merely names the
    file never reaches this check: only the executable position is examined.
    """
    text = str(token or "").strip().strip("\"'")
    if not text:
        return None
    match = _LIFECYCLE_SCRIPT_TOKEN_RE.search(text)
    return str(match.group("script")) if match else None


def _lifecycle_script_in_segment(segment: str) -> str | None:
    """Detect lifecycle script execution from one simple command's executable position."""
    tokens = _strip_shell_call_prefixes(_strip_privilege_command_prefixes(tokenize_command(segment)))
    if not tokens:
        return None

    script = _lifecycle_script_for_executable_token(tokens[0])
    if script is not None:
        return script

    command_name = normalize_command_name(tokens[0])
    if command_name in _LIFECYCLE_SHELL_WRAPPERS:
        for index, token in enumerate(tokens[1:], start=1):
            if str(token or "").strip().lower() not in _LIFECYCLE_WRAPPER_TARGET_FLAGS:
                continue
            if index + 1 >= len(tokens):
                continue
            script = _lifecycle_script_for_executable_token(tokens[index + 1])
            if script is not None:
                return script
        return None

    if command_name in _PROCESS_LAUNCH_COMMANDS:
        for target in _process_launch_target_tokens(tokens):
            script = _lifecycle_script_for_executable_token(target)
            if script is not None:
                return script
    return None


def _detect_direct_kait_lifecycle_script(command: str) -> ShellValidationFinding | None:
    """Fail closed on direct full-stack lifecycle script execution from generic shell.

    Managed restart owns continuity checkpoints, restart fencing, and successor
    readiness. Generic shell can still run an explicit preview, but it must not
    bypass that owner and kill the process currently delivering the turn.

    Only the executable position counts as an invocation. A read-only inspection that
    merely names the script — ``rg -n "Start-KAIT.ps1" scripts`` — must stay available,
    otherwise release provenance checks are blocked by the guard that protects them.
    """

    text = str(command or "").strip()
    if not text:
        return None
    lowered = text.lower()
    preview_requested = any(switch in lowered for switch in _KAIT_AI_SAFE_LIFECYCLE_PREVIEW_SWITCHES)

    for candidate in _candidate_command_texts(text):
        for segment in _split_shell_segments(candidate):
            script = _lifecycle_script_in_segment(segment)
            if script is None:
                continue
            if preview_requested:
                return ShellValidationFinding(
                    code="direct_kait_lifecycle_preview",
                    decision="require_approval",
                    layer="process_control",
                    reason="Direct KAIT lifecycle script preview requires explicit approval.",
                )
            return ShellValidationFinding(
                code="direct_kait_lifecycle_script",
                decision="deny",
                layer="process_control",
                reason=(
                    f"Direct {script} execution is denied from generic shell because it can terminate "
                    "the active response before restart continuity is committed. Use the admin managed "
                    "process_restart path instead."
                ),
            )
    return None


def _candidate_command_texts(command: str) -> tuple[str, ...]:
    candidates: list[str] = []
    seen: set[str] = set()
    current = str(command or "").strip()
    while current and current not in seen:
        candidates.append(current)
        seen.add(current)
        unwrapped = _unwrap_shell_wrapper(current)
        if not unwrapped or unwrapped in seen:
            break
        current = unwrapped
    return tuple(candidates)


def _build_shell_visibility_masks(text: str) -> tuple[str, str]:
    outside_any: list[str] = []
    outside_single: list[str] = []
    in_single = False
    in_double = False
    escaped = False

    for char in str(text or ""):
        if escaped:
            outside_any.append(" ")
            outside_single.append(" ")
            escaped = False
            continue

        if char == "\\" and not in_single:
            outside_any.append(" ")
            outside_single.append(" ")
            escaped = True
            continue

        if char == "'" and not in_double:
            outside_any.append(" ")
            outside_single.append(" ")
            in_single = not in_single
            continue

        if char == '"' and not in_single:
            outside_any.append(" ")
            outside_single.append(" ")
            in_double = not in_double
            continue

        outside_any.append(char if not in_single and not in_double else " ")
        outside_single.append(char if not in_single else " ")

    return "".join(outside_any), "".join(outside_single)


def _contains_disallowed_control_char(text: str) -> bool:
    for char in str(text or ""):
        if char in {"\t", "\n"}:
            continue
        codepoint = ord(char)
        if codepoint < 32 or codepoint == 127:
            return True
    return False


def _contains_unicode_invisible_char(text: str) -> bool:
    for char in str(text or ""):
        if char in {" ", "\t", "\n", "\r"}:
            continue
        if unicodedata.category(char) == "Cf":
            return True
        if char.isspace() and ord(char) > 127:
            return True
        if ord(char) in {0x00AD, 0x034F, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180E, 0x3164, 0xFFA0}:
            return True
    return False


def _count_compound_separators(outside_any_text: str) -> int:
    count = 0
    index = 0
    text = str(outside_any_text or "")
    length = len(text)

    while index < length:
        char = text[index]
        next_char = text[index + 1] if index + 1 < length else ""
        prev_char = text[index - 1] if index > 0 else ""

        if char == "\n":
            count += 1
        elif char == ";":
            count += 1
        elif char == "&":
            if next_char == "&":
                count += 1
                index += 2
                continue
            if prev_char != ">":
                count += 1
        elif char == "|":
            count += 1
            if next_char == "|":
                index += 2
                continue

        index += 1

    return count


def _contains_output_redirection(outside_any_text: str) -> bool:
    index = 0
    text = str(outside_any_text or "")
    length = len(text)

    while index < length:
        char = text[index]
        next_char = text[index + 1] if index + 1 < length else ""
        if char == ">":
            if next_char == "(":
                index += 2
                continue
            return True
        index += 1

    return False


def _contains_input_redirection(outside_any_text: str) -> bool:
    index = 0
    text = str(outside_any_text or "")
    length = len(text)

    while index < length:
        char = text[index]
        next_char = text[index + 1] if index + 1 < length else ""
        if char == "<":
            if next_char == "(":
                index += 2
                continue
            return True
        index += 1

    return False


def _contains_dangerous_env_reference(outside_single_text: str, outside_any_text: str) -> bool:
    if _ENV_REFERENCE_RE.search(outside_single_text):
        return True
    return _LD_PRELOAD_RE.search(outside_any_text) is not None


def _split_shell_segments(text: str) -> tuple[str, ...]:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    segments: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    index = 0
    length = len(normalized)

    while index < length:
        char = normalized[index]
        next_char = normalized[index + 1] if index + 1 < length else ""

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
            current.append(char)
            in_single = not in_single
            index += 1
            continue

        if char == '"' and not in_single:
            current.append(char)
            in_double = not in_double
            index += 1
            continue

        if not in_single and not in_double:
            separator_width = 0
            if char == "\n" or char == ";":
                separator_width = 1
            elif char in {"&", "|"}:
                separator_width = 2 if next_char == char else 1

            if separator_width:
                segment = "".join(current).strip()
                if segment:
                    segments.append(segment)
                current = []
                index += separator_width
                continue

        current.append(char)
        index += 1

    segment = "".join(current).strip()
    if segment:
        segments.append(segment)
    return tuple(segments)


def _strip_shell_call_prefixes(tokens: list[str]) -> list[str]:
    remaining = list(tokens)
    while remaining:
        command_name = normalize_command_name(remaining[0])
        raw = str(remaining[0] or "").strip().lower()
        if raw in _SHELL_CALL_PREFIXES or command_name in _SHELL_CALL_PREFIXES:
            remaining = remaining[1:]
            continue
        break
    return remaining


def _process_launch_target_tokens(tokens: list[str]) -> tuple[str, ...]:
    if len(tokens) <= 1:
        return ()
    command_name = normalize_command_name(tokens[0])
    tail = list(tokens[1:])

    if command_name in {"start-process", "saps"}:
        for index, token in enumerate(tail):
            normalized = str(token or "").strip().lower()
            if normalized in {"-filepath", "-file", "-path"} and index + 1 < len(tail):
                return (str(tail[index + 1] or ""),)
        for token in tail:
            text = str(token or "").strip()
            if text and not text.startswith("-"):
                return (text,)
        return ()

    if command_name == "start":
        candidates: list[str] = []
        for token in tail:
            text = str(token or "").strip()
            if not text:
                continue
            lower = text.lower()
            if lower in {"/b", "/d", "/i", "/max", "/min", "/wait", "/low", "/normal", "/high", "/realtime", "/abovenormal", "/belownormal"}:
                continue
            if lower.startswith("/"):
                continue
            candidates.append(text)
        if candidates:
            # cmd.exe `start` may accept an optional quoted title before the target.
            # If the first candidate is not executable/url-like but the second is,
            # validate the second as the launch target.
            if len(candidates) >= 2 and not _looks_like_gui_launch_target(candidates[0]):
                return (candidates[1],)
            return (candidates[0],)
    return ()


def _looks_like_gui_launch_target(token: str) -> bool:
    text = str(token or "").strip().strip("\"'").lower()
    if not text:
        return False
    command_name = normalize_command_name(text)
    if _URL_OPEN_TARGET_RE.match(text):
        return True
    if command_name in _BROWSER_SURFACE_COMMANDS or command_name in _GUI_SURFACE_COMMANDS:
        return True
    if any(text.endswith(suffix) for suffix in (".html", ".htm")):
        return True
    return False


def _looks_like_external_gui_surface_segment(segment: str) -> bool:
    tokens = _strip_shell_call_prefixes(tokenize_command(segment))
    if not tokens:
        return False

    command_name = normalize_command_name(tokens[0])
    if not command_name:
        return False

    if command_name in _DETACHED_GUI_LAUNCH_COMMANDS:
        if command_name in _PROCESS_LAUNCH_COMMANDS:
            return any(_looks_like_gui_launch_target(token) for token in _process_launch_target_tokens(tokens))
        return True
    if command_name in _BROWSER_SURFACE_COMMANDS or command_name in _GUI_SURFACE_COMMANDS:
        return True
    if len(tokens) >= 3 and command_name in _PYTHON_COMMANDS:
        for index, token in enumerate(tokens[1:-1], start=1):
            if str(token).strip().lower() == "-m" and normalize_command_name(tokens[index + 1]) == "webbrowser":
                return True
    if command_name in _WINDOWS_URL_HANDLER_COMMANDS:
        normalized_tail = " ".join(str(token or "").strip().lower() for token in tokens[1:])
        if "url.dll" in normalized_tail and "fileprotocolhandler" in normalized_tail:
            return True
    return _URL_OPEN_TARGET_RE.match(str(tokens[0] or "").strip().strip("\"'")) is not None


def _strip_privilege_command_prefixes(tokens: list[str]) -> list[str]:
    remaining = _strip_shell_call_prefixes(tokens)
    while remaining and normalize_command_name(remaining[0]) in _PRIVILEGE_COMMAND_PREFIXES:
        remaining = remaining[1:]
        while remaining and str(remaining[0] or "").strip().startswith("-"):
            remaining = remaining[1:]
    return remaining


def shell_simple_command_tokens(
    command: str,
    *,
    include_wrapped: bool,
    strip_launch_prefixes: bool,
) -> tuple[tuple[str, ...], ...]:
    """Token lists of every simple command in ``command``.

    ``include_wrapped`` also walks commands unwrapped from ``bash -c``-style
    wrappers; ``strip_launch_prefixes`` drops ``exec``/``nohup``/``sudo``-style
    launch prefixes so the effective program is first. Both widen what a
    restrictive rule sees; permissive matching should pass ``False`` for both.
    """

    texts = _candidate_command_texts(command) if include_wrapped else (str(command or "").strip(),)
    commands: list[tuple[str, ...]] = []
    for text in texts:
        for segment in _split_shell_segments(text):
            tokens = tokenize_command(segment)
            if strip_launch_prefixes:
                tokens = _strip_privilege_command_prefixes(tokens)
            if tokens:
                commands.append(tuple(tokens))
    return tuple(commands)


def _has_short_or_long_option(tokens: list[str], *, short: str, long: str) -> bool:
    for token in tokens:
        text = str(token or "").strip()
        if text == long:
            return True
        if text.startswith("-") and not text.startswith("--") and short.lower() in text[1:].lower():
            return True
    return False


def _is_host_root_target(token: str) -> bool:
    text = str(token or "").strip().strip("\"'")
    while text.startswith("//"):
        text = text[1:]
    return text in {"/", "/*", "/**", "/."}


def _is_raw_device_target(token: str) -> bool:
    text = str(token or "").strip().strip("\"'")
    return bool(_RAW_DEVICE_TARGET_RE.fullmatch(text))


def _looks_like_catastrophic_host_segment(segment: str) -> bool:
    tokens = _strip_privilege_command_prefixes(tokenize_command(segment))
    if not tokens:
        return False

    command_name = normalize_command_name(tokens[0])
    tail = list(tokens[1:])
    if command_name == "rm":
        recursive = _has_short_or_long_option(tail, short="r", long="--recursive")
        force = _has_short_or_long_option(tail, short="f", long="--force")
        return recursive and force and any(_is_host_root_target(token) for token in tail)

    if command_name == "dd":
        output_targets = [
            str(token or "").strip()[3:].strip("\"'")
            for token in tail
            if str(token or "").strip().lower().startswith("of=")
        ]
        return any(_is_raw_device_target(target) for target in output_targets)

    if command_name.startswith("mkfs."):
        return True

    if command_name == "chmod":
        recursive = _has_short_or_long_option(tail, short="r", long="--recursive")
        world_writable = any(str(token or "").strip() == "777" for token in tail)
        return recursive and world_writable and any(_is_host_root_target(token) for token in tail)

    return False


def detect_catastrophic_host_command(command: str) -> ShellValidationFinding | None:
    for candidate in _candidate_command_texts(command):
        outside_any_text, _outside_single_text = _build_shell_visibility_masks(candidate)
        if _FORK_BOMB_RE.search(outside_any_text) or _RAW_DEVICE_REDIRECT_RE.search(outside_any_text):
            return ShellValidationFinding(
                code="catastrophic_host_command",
                decision="deny",
                layer="host_safety",
                reason="Command matches a catastrophic host or raw-device mutation pattern.",
            )
        for segment in _split_shell_segments(candidate):
            if _looks_like_catastrophic_host_segment(segment):
                return ShellValidationFinding(
                    code="catastrophic_host_command",
                    decision="deny",
                    layer="host_safety",
                    reason="Command matches a catastrophic host or raw-device mutation pattern.",
                )
    return None


def detect_external_gui_surface_launch(command: str) -> ShellValidationFinding | None:
    for candidate in _candidate_command_texts(command):
        for segment in _split_shell_segments(candidate):
            if _looks_like_external_gui_surface_segment(segment):
                return ShellValidationFinding(
                    code="external_gui_surface_launch",
                    decision="deny",
                    layer="authority",
                    reason=(
                        "Command launches a browser or detached GUI surface outside viewport authority. "
                        "Use the browser/viewport tool surface instead."
                    ),
                )
    return None


def _validate_single_command_text(command: str) -> tuple[ShellValidationFinding, ...]:
    findings: list[ShellValidationFinding] = []
    seen_codes: set[str] = set()
    text = str(command or "")
    outside_any_text, outside_single_text = _build_shell_visibility_masks(text)

    def add_finding(code: str, decision: str, layer: str, reason: str) -> None:
        if code in seen_codes:
            return
        seen_codes.add(code)
        findings.append(ShellValidationFinding(code=code, decision=decision, layer=layer, reason=reason))

    gui_surface_finding = detect_external_gui_surface_launch(text)
    kait_lifecycle_finding = _detect_direct_kait_lifecycle_script(text)

    catastrophic_host_finding = detect_catastrophic_host_command(text)
    if catastrophic_host_finding is not None:
        add_finding(
            code=catastrophic_host_finding.code,
            decision=catastrophic_host_finding.decision,
            layer=catastrophic_host_finding.layer,
            reason=catastrophic_host_finding.reason,
        )
    if gui_surface_finding is not None:
        add_finding(
            code=gui_surface_finding.code,
            decision=gui_surface_finding.decision,
            layer=gui_surface_finding.layer,
            reason=gui_surface_finding.reason,
        )
    if kait_lifecycle_finding is not None:
        add_finding(
            code=kait_lifecycle_finding.code,
            decision=kait_lifecycle_finding.decision,
            layer=kait_lifecycle_finding.layer,
            reason=kait_lifecycle_finding.reason,
        )

    if _contains_disallowed_control_char(text):
        add_finding(
            code="control_character",
            decision="deny",
            layer="lexical",
            reason="Command contains control characters outside the allowed tab/newline set.",
        )

    if _contains_unicode_invisible_char(text):
        add_finding(
            code="unicode_invisible_whitespace",
            decision="require_approval",
            layer="lexical",
            reason="Command contains invisible or non-standard Unicode whitespace characters.",
        )

    if "\n" in outside_any_text:
        add_finding(
            code="unquoted_newline",
            decision="require_approval",
            layer="structure",
            reason="Command contains an unquoted newline.",
        )

    if _count_compound_separators(outside_any_text) > _MAX_COMPOUND_SEPARATORS:
        add_finding(
            code="compound_fanout_overflow",
            decision="require_approval",
            layer="structure",
            reason=f"Command exceeds the compound separator review budget of {_MAX_COMPOUND_SEPARATORS}.",
        )

    stripped_unquoted = outside_any_text.lstrip()
    if stripped_unquoted.startswith(_LEADING_OPERATOR_FRAGMENTS):
        add_finding(
            code="leading_operator_fragment",
            decision="deny",
            layer="structure",
            reason="Command starts with a continuation or leading operator fragment.",
        )

    if "`" in outside_single_text:
        add_finding(
            code="backtick_substitution",
            decision="require_approval",
            layer="expansion",
            reason="Command uses backtick command substitution.",
        )

    if "$(" in outside_single_text:
        add_finding(
            code="command_substitution",
            decision="require_approval",
            layer="expansion",
            reason="Command uses $(...) command substitution.",
        )

    if "<(" in outside_any_text or ">(" in outside_any_text:
        add_finding(
            code="process_substitution",
            decision="require_approval",
            layer="expansion",
            reason="Command uses process substitution.",
        )

    if _contains_output_redirection(outside_any_text):
        add_finding(
            code="output_redirection",
            decision="require_approval",
            layer="redirection",
            reason="Command uses output redirection.",
        )

    if _contains_input_redirection(outside_any_text):
        add_finding(
            code="input_redirection",
            decision="require_approval",
            layer="redirection",
            reason="Command uses input redirection.",
        )

    if _contains_dangerous_env_reference(outside_single_text, outside_any_text):
        add_finding(
            code="dangerous_env_reference",
            decision="require_approval",
            layer="environment",
            reason="Command references a high-risk shell environment variable.",
        )

    return tuple(findings)


def validate_shell_execution(
    command: str,
    *,
    action: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> ShellValidationResult:
    _ = args
    normalized_action = str(action or "").strip().lower()
    normalized_tool_name = str(tool_name or "").strip().lower()
    if normalized_action not in _ALLOWED_ACTIONS:
        return _pass_result()
    if normalized_tool_name and normalized_tool_name not in _ALLOWED_TOOL_NAMES:
        return _pass_result()

    text = str(command or "").strip()
    if not text:
        return _pass_result()

    findings: list[ShellValidationFinding] = []
    seen_finding_keys: set[tuple[str, str, str, str]] = set()
    for candidate in _candidate_command_texts(text):
        for finding in _validate_single_command_text(candidate):
            finding_key = (finding.code, finding.decision, finding.layer, finding.reason)
            if finding_key in seen_finding_keys:
                continue
            seen_finding_keys.add(finding_key)
            findings.append(finding)

    finding_tuple = tuple(findings)
    return ShellValidationResult(decision=_merge_decision(finding_tuple), findings=finding_tuple)
