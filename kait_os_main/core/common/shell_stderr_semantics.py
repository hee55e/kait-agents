"""Shell stderr semantics: what a stderr stream *means* for exit interpretation.

Single owner of the stderr-meaning rules shared by the terminal command runner and
``shell_result_semantics``:

- PowerShell CLIXML stderr decoding (progress-record noise removal, error-record
  extraction, ``_xHHHH_`` / ANSI cleanup).
- PowerShell error-record signal detection (``stderr_contains_error_signal``).
- Advisory-line classification: diagnostics that tools write to stderr without
  meaning failure (``warning:``/``hint:``/``note:`` prefixes, Python ``warnings``
  output).  A stderr stream made only of advisory lines never, by itself, turns a
  neutral exit code (grep "no matches", ``git diff`` "files differ", PowerShell
  bounded-pipeline broken pipe) into a failure.

Terminal status derivation, ``command_success`` resolution, and the failure
summary line all consume the same assessment so they cannot disagree about one
stderr stream.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

_CLIXML_HEADER = "#< CLIXML"
_POWERSHELL_PROGRESS_OBJ_RE = re.compile(
    r"<Obj\b(?=[^>]*\bS=\"progress\")[^>]*>.*?</Obj>",
    re.IGNORECASE | re.DOTALL,
)
_POWERSHELL_EMPTY_OBJS_RE = re.compile(r"<Objs\b[^>]*>\s*</Objs>", re.IGNORECASE | re.DOTALL)
_POWERSHELL_ERROR_STRING_RE = re.compile(
    r"<S\b(?=[^>]*\bS=\"Error\")[^>]*>(.*?)</S>",
    re.IGNORECASE | re.DOTALL,
)
_POWERSHELL_ANY_STRING_RE = re.compile(r"<S\b[^>]*>(.*?)</S>", re.IGNORECASE | re.DOTALL)
_POWERSHELL_XML_ESCAPED_CHAR_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_POWERSHELL_ERROR_MARKERS = (
    '<S S="Error">',
    "FullyQualifiedErrorId",
    "CategoryInfo",
    "PSInvalidOperationException",
    "Write-Error:",
    "At line:",
)
_POWERSHELL_ERROR_HINT = "PowerShell reported error-like stderr records; inspect stderr even if exit_code is 0."

# Advisory lines are matched one line at a time.  A line that begins with
# whitespace directly after an advisory line is its continuation (source context
# printed by compilers and the Python warnings module).
_ADVISORY_LINE_PATTERNS = (
    # git (`warning: LF will be replaced by CRLF`, `hint: ...`), gcc/clang, pip,
    # PowerShell Write-Warning (`WARNING: ...`).
    re.compile(r"^(?:warning|hint|note)\s*:", re.IGNORECASE),
    # Python warnings module: `path.py:12: DeprecationWarning: message`.
    re.compile(r"^\S.*?:\d+:\s*(?:[A-Za-z_][\w.]*\.)?[A-Za-z_]\w*Warning:"),
)


@dataclass(frozen=True)
class ShellStderrAssessment:
    """Decoded stderr plus the flags the runner exposes alongside it."""

    text: str
    noise_filtered: bool
    error_signal: bool

    @property
    def error_hint(self) -> str | None:
        return _POWERSHELL_ERROR_HINT if self.error_signal else None


def _coerce_text(stderr_text: str | bytes | None) -> str:
    if stderr_text is None:
        return ""
    if isinstance(stderr_text, bytes):
        return stderr_text.decode("utf-8", errors="replace")
    return str(stderr_text)


def _decode_powershell_xml_escaped_chars(text: str) -> str:
    if not text:
        return text

    def replace_match(match: re.Match[str]) -> str:
        try:
            return chr(int(match.group(1), 16))
        except Exception:
            return match.group(0)

    return _POWERSHELL_XML_ESCAPED_CHAR_RE.sub(replace_match, text)


def _normalize_powershell_clixml_text(text: str) -> str:
    decoded = _decode_powershell_xml_escaped_chars(html.unescape(text or ""))
    decoded = _ANSI_ESCAPE_RE.sub("", decoded)
    decoded = decoded.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in decoded.split("\n")]
    return "\n".join(line for line in lines if line.strip()).strip()


def _decode_powershell_clixml(text: str) -> tuple[str, bool]:
    if not text:
        return text, False
    if _CLIXML_HEADER not in text and "<Objs" not in text:
        return text, False

    matches = _POWERSHELL_ERROR_STRING_RE.findall(text)
    if not matches:
        matches = _POWERSHELL_ANY_STRING_RE.findall(text)
    if not matches:
        return text, False

    decoded_parts = [_normalize_powershell_clixml_text(part) for part in matches]
    decoded_parts = [part for part in decoded_parts if part]
    if not decoded_parts:
        return "", True
    return "\n".join(decoded_parts).strip(), True


def detect_powershell_stderr_signal(text: str | None) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    return any(marker in text for marker in _POWERSHELL_ERROR_MARKERS)


def _strip_powershell_progress_noise(text: str) -> tuple[str, bool]:
    if not text:
        return text, False

    cleaned, changed = _decode_powershell_clixml(text)
    if _CLIXML_HEADER in cleaned:
        before_marker_strip = cleaned
        cleaned = (
            cleaned.replace(f"{_CLIXML_HEADER}\r\n", "", 1)
            .replace(f"{_CLIXML_HEADER}\n", "", 1)
            .replace(_CLIXML_HEADER, "", 1)
        )
        changed = cleaned != before_marker_strip or changed

    without_progress = _POWERSHELL_PROGRESS_OBJ_RE.sub("", cleaned)
    if without_progress != cleaned:
        cleaned = without_progress
        changed = True

    without_empty_wrapper = _POWERSHELL_EMPTY_OBJS_RE.sub("", cleaned)
    if without_empty_wrapper != cleaned:
        cleaned = without_empty_wrapper
        changed = True

    if changed and not detect_powershell_stderr_signal(cleaned):
        cleaned = cleaned.strip()
    return cleaned, changed


def assess_shell_stderr(stderr_text: str | bytes | None) -> ShellStderrAssessment:
    """Decode PowerShell transport noise and flag error records in one pass."""
    cleaned, noise_filtered = _strip_powershell_progress_noise(_coerce_text(stderr_text))
    return ShellStderrAssessment(
        text=cleaned,
        noise_filtered=noise_filtered,
        error_signal=detect_powershell_stderr_signal(cleaned),
    )


def _is_advisory_line(line: str) -> bool:
    return any(pattern.match(line) for pattern in _ADVISORY_LINE_PATTERNS)


def failure_evidence_lines(stderr_text: str | bytes | None) -> list[str]:
    """Non-blank stderr lines that are not advisory (warning/hint/note) output.

    Advisory continuation lines (indented lines directly following an advisory
    line) are dropped together with the advisory line they belong to.
    """
    evidence: list[str] = []
    in_advisory_block = False
    for raw_line in _coerce_text(stderr_text).splitlines():
        if not raw_line.strip():
            continue
        if _is_advisory_line(raw_line.lstrip()) and not raw_line[:1].isspace():
            in_advisory_block = True
            continue
        if in_advisory_block and raw_line[:1].isspace():
            continue
        in_advisory_block = False
        evidence.append(raw_line.strip())
    return evidence


def stderr_blocks_neutral_exit(stderr_text: str | bytes | None) -> bool:
    """True when stderr carries failure evidence that must veto a neutral exit code.

    PowerShell error records always veto.  Otherwise stderr vetoes only when at
    least one line is not advisory output.
    """
    assessment = assess_shell_stderr(stderr_text)
    if assessment.error_signal:
        return True
    return bool(failure_evidence_lines(assessment.text))


def first_failure_evidence_line(*, stdout_text: str | None, stderr_text: str | bytes | None) -> str | None:
    """The single line that best explains a non-zero exit.

    Order: first non-advisory stderr line, then first stdout line, then the first
    stderr line even if advisory (it is the only evidence the process left).
    """
    evidence = failure_evidence_lines(stderr_text)
    if evidence:
        return evidence[0]
    stdout_lines = [line.strip() for line in str(stdout_text or "").splitlines() if line.strip()]
    if stdout_lines:
        return stdout_lines[0]
    stderr_lines = [line.strip() for line in _coerce_text(stderr_text).splitlines() if line.strip()]
    if stderr_lines:
        return stderr_lines[0]
    return None


__all__ = [
    "ShellStderrAssessment",
    "assess_shell_stderr",
    "detect_powershell_stderr_signal",
    "failure_evidence_lines",
    "first_failure_evidence_line",
    "stderr_blocks_neutral_exit",
]
