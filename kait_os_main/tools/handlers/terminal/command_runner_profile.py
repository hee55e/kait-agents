import base64
import codecs
import locale
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Tuple

_ALLOWED_PROFILES = {
    "auto",
    "powershell",
    "command_prompt",
    "git_bash",
    "wsl",
    "posix",
    "win_utf8",
    "win_cmd",
    "win_powershell",
}
_PROFILE_ALIASES = {
    "cmd": "command_prompt",
    "cmd.exe": "command_prompt",
    "commandprompt": "command_prompt",
    "pwsh": "powershell",
    "power_shell": "powershell",
    "win_ps": "powershell",
    "win_cmd": "command_prompt",
    "win_powershell": "powershell",
    "gitbash": "git_bash",
    "git-bash": "git_bash",
}
_ENCODING_ALIASES = {
    "ms949": "cp949",
    "euc-kr": "cp949",
    "euckr": "cp949",
}
_POWERSHELL_EXEC_RE = re.compile(r"(?is)^\s*(?:powershell(?:\.exe)?|pwsh(?:\.exe)?)\b")
_POWERSHELL_START_RE = re.compile(
    r"""(?is)^\s*(?:
        \$[A-Za-z_][\w:]*\s*=|
        (?:Get|Set|New|Remove|Write|Start|Stop|Test|Invoke|Select|Import|Export|ConvertTo|ConvertFrom|ForEach|Where|Measure|Out)-[A-Za-z][\w-]*\b|
        (?:param|function|filter|trap)\b|
        &\s*(?:\{|\$)
    )""",
    re.VERBOSE,
)
_POWERSHELL_ASSIGNMENT_RE = re.compile(r"(?is)(?:^|[;\n])\s*\$[A-Za-z_][\w:]*\s*=")
_POWERSHELL_VARIABLE_REF_RE = re.compile(
    r"(?is)(?:^|[;\n])\s*\$[A-Za-z_][\w:]*\s*(?:[.;|)]|\[|\r?\n|$)"
)
_POWERSHELL_INLINE_RE = re.compile(
    r"(?is)(?:^|[;\n])\s*(?:\$ErrorActionPreference\b|\$PSVersionTable\b|\$env:[A-Za-z_][\w]*\b)"
)
_POWERSHELL_HERESTRING_RE = re.compile(r'(?is)(?:^|[\s;|&()])@["\']\s*(?:\r?\n)')
_POWERSHELL_FILE_RE = re.compile(
    r"(?is)\bpowershell(?:\.exe)?\b(?P<prefix>.*?)-file\b\s+(?P<path>\"[^\"]+\"|'[^']+'|\S+)"
)


def _is_explicit_powershell_command(command: str | None) -> bool:
    return bool(command and _POWERSHELL_EXEC_RE.match(command))


def _looks_like_powershell_syntax(command: str | None) -> bool:
    if not command:
        return False
    text = str(command).strip()
    if not text:
        return False
    if _is_explicit_powershell_command(text):
        return True
    if _POWERSHELL_START_RE.search(text):
        return True
    if _POWERSHELL_ASSIGNMENT_RE.search(text):
        return True
    if _POWERSHELL_VARIABLE_REF_RE.search(text):
        return True
    if _POWERSHELL_INLINE_RE.search(text):
        return True
    if _POWERSHELL_HERESTRING_RE.search(text):
        return True
    return False


def _normalize_profile(
    profile: str | None,
    tool_name: str,
    platform: str,
    *,
    command: str | None = None,
) -> Tuple[str | None, str | None]:
    """Resolve profile to a concrete execution profile."""
    _ = tool_name
    requested = (profile or "auto").strip().lower()
    raw = _PROFILE_ALIASES.get(requested, requested)
    if raw not in _ALLOWED_PROFILES:
        return None, f"Invalid profile: {profile}. Allowed: {', '.join(sorted(_ALLOWED_PROFILES))}"

    if raw == "auto":
        if platform == "win32":
            # Windows defaults to cmd compatibility, but promote to PowerShell
            # for obvious PowerShell syntax to avoid cmd parser failures.
            if _looks_like_powershell_syntax(command) and not _is_explicit_powershell_command(command):
                return "powershell", None
            return "win_cmd", None
        return "posix", None

    return raw, None


def _normalize_encoding(encoding: str | None, profile: str, platform: str) -> Tuple[str | None, str | None]:
    """Resolve encoding, honoring profile defaults."""
    raw = (encoding or "auto").strip().lower()
    if raw == "auto":
        if platform == "win32":
            if profile == "win_utf8":
                return "utf-8", None
            if profile in {"command_prompt", "powershell", "git_bash", "wsl", "posix", "win_cmd", "win_powershell"}:
                return locale.getpreferredencoding(False) or "cp949", None
        return "utf-8", None

    normalized = _ENCODING_ALIASES.get(raw, raw)
    try:
        codecs.lookup(normalized)
    except LookupError:
        return None, f"Invalid encoding: {encoding}"

    return normalized, None


def _unquote_token(token: str) -> tuple[str, str]:
    stripped = token.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {'"', "'"}:
        return stripped[1:-1], stripped[0]
    return stripped, ""


def _quote_token(path_value: str, quote_char: str) -> str:
    if quote_char == "'":
        return f"'{path_value}'"
    if quote_char == '"':
        return f'"{path_value}"'
    if any(ch.isspace() for ch in path_value):
        return f'"{path_value}"'
    return path_value


def _is_utf8_no_bom_with_non_ascii(raw: bytes) -> bool:
    if not raw or raw.startswith(codecs.BOM_UTF8):
        return False
    if all(byte < 0x80 for byte in raw):
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _build_compat_script_path(original_path: Path) -> Path:
    stem = original_path.stem or "script"
    suffix = original_path.suffix or ".ps1"
    for _ in range(8):
        candidate = original_path.with_name(f"{stem}.kait_utf8bom_{uuid.uuid4().hex[:8]}{suffix}")
        if not candidate.exists():
            return candidate
    return original_path.with_name(f"{stem}.kait_utf8bom_{uuid.uuid4().hex}{suffix}")


def _prepare_windows_powershell_file_encoding(
    command: str,
    platform: str,
) -> tuple[str, str | None]:
    """
    On Windows PowerShell 5.1, UTF-8 (without BOM) .ps1 files can be decoded as ANSI,
    causing mojibake for non-ASCII literals. Detect `powershell ... -File <script.ps1>`
    and switch to a UTF-8 BOM compatibility copy in the same directory.
    """
    if platform != "win32":
        return command, None

    match = _POWERSHELL_FILE_RE.search(command)
    if not match:
        return command, None

    path_token = match.group("path")
    script_text, quote_char = _unquote_token(path_token)
    if not script_text.lower().endswith(".ps1"):
        return command, None

    script_path = Path(script_text).expanduser()
    try:
        script_path = script_path.resolve()
    except Exception:
        return command, None
    if not script_path.is_file():
        return command, None

    try:
        raw = script_path.read_bytes()
    except OSError:
        return command, None
    if not _is_utf8_no_bom_with_non_ascii(raw):
        return command, None

    compat_path = _build_compat_script_path(script_path)
    try:
        compat_path.write_bytes(codecs.BOM_UTF8 + raw)
    except OSError:
        return command, None

    compat_token = _quote_token(str(compat_path), quote_char)
    rewritten = command[: match.start("path")] + compat_token + command[match.end("path") :]
    return rewritten, str(compat_path)


def _cleanup_temporary_powershell_script(path: str | None) -> None:
    if not path:
        return
    try:
        candidate = Path(path)
        if candidate.is_file():
            candidate.unlink(missing_ok=True)
    except Exception:
        return


def _powershell_command_suppresses_nonterminating_errors(command: str | None) -> bool:
    text = str(command or "")
    if re.search(r"(?is)-ErrorAction\s+(?:SilentlyContinue|Ignore)\b", text):
        return True
    return bool(
        re.search(
            r"(?is)\$ErrorActionPreference\s*=\s*(['\"])(?:SilentlyContinue|Ignore)\1",
            text,
        )
    )


def _wrap_powershell_encoded_command(command: str) -> str:
    """
    Preserve native-process exit codes when PowerShell is launched through
    -EncodedCommand.

    PowerShell collapses a failing native command such as ``python ...; exit 7``
    to process exit code 1 when no explicit ``exit $LASTEXITCODE`` is present.
    The shell tool result must expose the original native code because test
    runners, linters, and build tools use distinct non-zero codes as contract
    signals. Capture ``$?`` immediately after the user command before any
    wrapper assignment can overwrite it, then map a failing native command back
    to ``$LASTEXITCODE``.

    Non-terminating PowerShell errors intentionally hidden with
    ``-ErrorAction SilentlyContinue``/``Ignore`` (or the equivalent preference)
    can leave ``$?`` false while still producing the requested useful output.
    Preserve that explicit suppression contract; otherwise retain PowerShell's
    normal false-``$?`` failure signal. Terminating errors exit before this
    trailer and keep their native PowerShell process outcome.
    """
    user_command = str(command or "").rstrip()
    suppresses_nonterminating_errors = _powershell_command_suppresses_nonterminating_errors(user_command)
    false_success_guard = (
        ""
        if suppresses_nonterminating_errors
        else "if (-not $__kaitShellLastSuccess) { exit 1 }"
    )
    return "\n".join(
        (
            "$global:LASTEXITCODE = $null",
            user_command,
            "$__kaitShellLastSuccess = $?",
            "$__kaitShellNativeExitCode = $global:LASTEXITCODE",
            "if ($null -ne $__kaitShellNativeExitCode -and -not $__kaitShellLastSuccess) { exit $__kaitShellNativeExitCode }",
            false_success_guard,
            "exit 0",
            "",
        )
    )


def _encode_powershell_command(command: str) -> str:
    wrapped_command = _wrap_powershell_encoded_command(command)
    return base64.b64encode(wrapped_command.encode("utf-16le")).decode("ascii")


def _quote_for_shell_single(text: str) -> str:
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def _windows_git_bash_command() -> str:
    roots = [
        os.getenv("ProgramW6432"),
        os.getenv("ProgramFiles"),
        os.getenv("ProgramFiles(x86)"),
        r"C:\Program Files",
        r"C:\Program Files (x86)",
    ]
    suffixes = [
        os.path.join("Git", "bin", "bash.exe"),
        os.path.join("Git", "usr", "bin", "bash.exe"),
    ]
    for root in roots:
        if not root:
            continue
        for suffix in suffixes:
            path = os.path.join(root, suffix)
            if os.path.exists(path):
                return path
    return "bash.exe"


def _resolve_powershell_executable(platform: str) -> str:
    """Resolve the modern PowerShell executable first, with Windows PowerShell as fallback."""
    if platform != "win32":
        # Keep non-Windows resolution platform-stable. The host running tests may
        # be Windows, so do not let a Windows PATH powershell.exe leak into the
        # Linux/macOS command contract.
        return "pwsh"

    path_candidate = shutil.which("pwsh.exe") or shutil.which("pwsh")
    if path_candidate:
        return path_candidate

    candidate_paths = [
        os.path.join(os.getenv("ProgramFiles") or r"C:\Program Files", "PowerShell", "7", "pwsh.exe"),
        os.path.join(os.getenv("ProgramFiles") or r"C:\Program Files", "PowerShell", "7-preview", "pwsh.exe"),
        os.path.join(os.getenv("LOCALAPPDATA") or "", "Programs", "PowerShell", "7", "pwsh.exe"),
        os.path.join(os.getenv("LOCALAPPDATA") or "", "Microsoft", "WindowsApps", "pwsh.exe"),
    ]
    for candidate in candidate_paths:
        if candidate and os.path.exists(candidate):
            return candidate
    return "powershell.exe"


def _build_powershell_command(command: str, platform: str) -> str:
    if _is_explicit_powershell_command(command):
        return _normalize_windows_quoted_command(command, platform)
    encoded_command = _encode_powershell_command(command)
    executable = _resolve_powershell_executable(platform)
    execution_policy = " -ExecutionPolicy Bypass" if platform == "win32" else ""
    return (
        f"{subprocess.list2cmdline([executable])} -NoLogo -NoProfile -NonInteractive"
        f"{execution_policy} -EncodedCommand {encoded_command}"
    )


def _build_command_prompt_command(command: str, platform: str) -> str:
    if platform != "win32":
        return f"/bin/sh -lc {_quote_for_shell_single(command)}"
    return _normalize_windows_quoted_command(command, platform)


def _build_git_bash_command(command: str, platform: str) -> str:
    if platform == "win32":
        bash = _windows_git_bash_command()
        # cmd.exe is the outer shell on Windows and does not treat single quotes as
        # quoting: a POSIX-quoted payload lets cmd consume ``|``, ``&`` and ``>``
        # before bash ever sees them (measured 2026-12-29: an rg pattern with ``|``
        # inside single quotes exited 255 with "'...' is not recognized"). Quote the
        # whole argv for cmd so the payload reaches bash verbatim.
        return subprocess.list2cmdline([bash, "--login", "-lc", command])
    return f"bash -lc {_quote_for_shell_single(command)}"


def _build_wsl_command(command: str, platform: str) -> str:
    if platform != "win32":
        return f"wsl -e sh -lc {_quote_for_shell_single(command)}"
    return f"wsl.exe -e sh -lc {_quote_for_shell_single(command)}"


def _build_posix_command(command: str, platform: str) -> str:
    if platform == "win32":
        return f"wsl.exe -e sh -lc {_quote_for_shell_single(command)}"
    return f"/bin/sh -lc {_quote_for_shell_single(command)}"


def _build_shell_command(command: str, profile: str, platform: str) -> str:
    """Build command with canonical shell-mode wrappers."""
    if profile in {"powershell", "win_powershell"}:
        return _build_powershell_command(command, platform)
    if profile in {"command_prompt", "win_cmd"}:
        return _build_command_prompt_command(command, platform)
    if profile == "git_bash":
        return _build_git_bash_command(command, platform)
    if profile == "wsl":
        return _build_wsl_command(command, platform)
    if profile == "posix":
        return _build_posix_command(command, platform)

    if platform == "win32":
        normalized_command = _normalize_windows_quoted_command(command, platform)
        if profile == "win_utf8":
            # Keep cmd semantics but make preflight quiet when chcp is unavailable.
            return f"(chcp 65001 > NUL 2> NUL) & {normalized_command}"
        return normalized_command

    return _normalize_windows_quoted_command(command, platform)


def _normalize_windows_quoted_command(command: str, platform: str) -> str:
    """
    Normalize POSIX-style quoted command strings for cmd.exe execution.

    Some callers build commands using ``shlex.quote`` (single-quote based).
    On Windows cmd.exe, single quotes are not argument delimiters, which can
    terminate commands immediately. Convert that subset into cmd-safe quoting.
    """
    if platform != "win32":
        return command

    stripped = command.strip()
    if "'" not in stripped:
        return command

    try:
        tokens = shlex.split(stripped, posix=True)
    except ValueError:
        return command

    if not tokens:
        return command

    return subprocess.list2cmdline(tokens)


def _apply_profile_env(env: dict[str, str], profile: str, platform: str) -> None:
    """Apply profile-specific environment tweaks."""
    if platform == "win32" and profile == "win_utf8":
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return

    if platform != "win32" and profile == "posix":
        env.setdefault("LC_ALL", "C.UTF-8")
        env.setdefault("LANG", "C.UTF-8")


def _count_replacements(text: str) -> int:
    """Count Unicode replacement characters in decoded text."""
    return text.count("\ufffd")


def _choose_decoding_encoding(data: bytes, encoding: str, profile: str, platform: str) -> str:
    """Choose the least-lossy Windows subprocess output decoding.

    A PowerShell process and a native child launched by it do not necessarily
    write the same encoding to the shared stdout pipe. Windows PowerShell
    cmdlets commonly emit the active console encoding, while Python can emit
    UTF-8 via ``PYTHONUTF8``/``PYTHONIOENCODING``. Keep the requested/profile
    hint when it is lossless; otherwise choose the lossless UTF-8/CP949 fallback.
    """
    if not data or platform != "win32":
        return encoding

    candidates: list[str] = []
    for candidate in (encoding, "utf-8", "cp949"):
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    best_encoding = encoding
    best_replacements: int | None = None
    for candidate in candidates:
        try:
            decoded = data.decode(candidate, errors="replace")
        except (LookupError, UnicodeDecodeError):
            continue
        replacements = _count_replacements(decoded)
        if best_replacements is None or replacements < best_replacements:
            best_encoding = candidate
            best_replacements = replacements
        if replacements == 0:
            return candidate

    return best_encoding


def _build_cmd_cd_hint(command: str, platform: str, profile: str | None = None) -> str | None:
    """
    Explain a common Windows cmd pitfall:
    `%CD%` is expanded before chained commands execute.
    """
    if platform != "win32":
        return None
    if profile in {"powershell", "win_powershell"}:
        return None
    if "%CD%" not in command.upper():
        return None
    return (
        "On cmd.exe, %CD% may be expanded before chained commands run. "
        "For post-cd checks, prefer `cd` output or use `cmd /v:on` with `!CD!`."
    )


def _build_cwd_policy_hint(allowed_dirs: list[str]) -> str:
    """Return a compact remediation hint for cwd policy failures."""
    if not allowed_dirs:
        return "Set cwd to an allowed directory."
    return f"Set cwd to one of allowed_working_directories (e.g. {allowed_dirs[0]})."


def _path_is_within(path: Path, root: Path) -> bool:
    """Check if path is within root (best-effort, Windows safe)."""
    try:
        return path.is_relative_to(root)
    except ValueError:
        pass

    if sys.platform == "win32":
        path_str = str(path).casefold()
        root_str = str(root).casefold().rstrip("\\/")
        if path_str == root_str:
            return True
        return path_str.startswith(root_str + os.sep)

    return False


def _is_path_allowed(path: Path, allowed_dirs: list[str]) -> bool:
    """Allow all if no policy, else ensure path is within allowed roots."""
    if not allowed_dirs:
        return True

    for entry in allowed_dirs:
        try:
            root = Path(entry).expanduser().resolve()
        except Exception:
            continue
        if _path_is_within(path, root):
            return True

    return False
