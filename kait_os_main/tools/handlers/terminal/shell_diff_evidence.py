from __future__ import annotations

import re
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_GIT_DIFF_COMMAND_RE = re.compile(r"\b(?:git\s+(?:--no-pager\s+)?diff|diff\s+(?:-[\w-]+\s+)*-(?:u|U)\b|diff\s+(?:-[\w-]+\s+)*--unified\b)", re.I)
_GIT_DIFF_HEADER_RE = re.compile(r"^diff --git\s+(?:\"?a/(.*?)\"?)\s+(?:\"?b/(.*?)\"?)$")
_DIFF_ADDED_FILE_RE = re.compile(r"^\+\+\+\s+(.+)$")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", str(text or ""))


def _normalize_diff_text(text: str) -> str:
    return _strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")


def _normalize_path(raw: str | None) -> str | None:
    if not raw:
        return None
    value = str(raw).strip().strip('"')
    if value.startswith("a/") or value.startswith("b/"):
        value = value[2:]
    value = value.replace("\\", "/").strip()
    if not value or value == "/dev/null":
        return None
    return value


def _looks_like_diff_command(command: str | None) -> bool:
    return bool(_GIT_DIFF_COMMAND_RE.search(str(command or "")))


def _summarize_unified_diff(diff_text: str) -> dict[str, int] | None:
    added = 0
    removed = 0
    hunks = 0
    for line in diff_text.split("\n"):
        if line.startswith("@@"):
            hunks += 1
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    if hunks <= 0 or (added <= 0 and removed <= 0):
        return None
    return {"added": added, "removed": removed, "hunks": hunks, "diff_chars": len(diff_text)}


def _extract_unified_diff_sections(diff_text: str) -> list[dict[str, Any]]:
    lines = _normalize_diff_text(diff_text).split("\n")
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            return
        section_lines = current.get("lines") or []
        if any(str(line).startswith("@@") for line in section_lines):
            section_text = "\n".join(str(line) for line in section_lines)
            stats = _summarize_unified_diff(section_text)
            if stats is not None:
                sections.append(
                    {
                        "path": current.get("path"),
                        "stats": stats,
                        "diff_preview": section_text[:4000],
                    }
                )
        current = None

    for line in lines:
        git_match = _GIT_DIFF_HEADER_RE.match(line)
        if git_match:
            flush()
            current = {"path": _normalize_path(git_match.group(2) or git_match.group(1)), "lines": [line]}
            continue

        if current is None and (line.startswith("--- ") or line.startswith("+++ ")):
            current = {"path": None, "lines": []}

        if current is None:
            continue

        current["lines"].append(line)
        plus_match = _DIFF_ADDED_FILE_RE.match(line)
        if plus_match and not current.get("path"):
            current["path"] = _normalize_path(plus_match.group(1))

    flush()
    return sections


def build_shell_diff_evidence(
    *,
    command: str | None,
    stdout_text: str | None,
    stdout_truncated: bool = False,
    shell_ui: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build structured shell diff evidence for complete unified-diff stdout.

    This is presentation evidence over shell stdout. It does not claim that shell
    execution was the mutation owner. Truncated tail-only output is deliberately
    rejected so +/- counts do not become misleading.
    """

    if stdout_truncated:
        return None
    if not _looks_like_diff_command(command):
        return None
    normalized = _normalize_diff_text(stdout_text or "")
    if "@@" not in normalized:
        return None
    if not re.search(r"(^|\n)(diff --git\s|---\s|\+\+\+\s)", normalized):
        return None

    files = _extract_unified_diff_sections(normalized)
    if not files:
        return None

    total = {"added": 0, "removed": 0, "hunks": 0, "diff_chars": 0}
    for file in files:
        stats = file.get("stats") or {}
        total["added"] += int(stats.get("added") or 0)
        total["removed"] += int(stats.get("removed") or 0)
        total["hunks"] += int(stats.get("hunks") or 0)
        total["diff_chars"] += int(stats.get("diff_chars") or 0)

    evidence = {
        "kind": "unified_diff_stdout",
        "source": "stdout",
        "command": command,
        "complete": True,
        "files": files,
        "stats": total,
    }
    if isinstance(shell_ui, dict):
        shell_ui["diff_evidence"] = evidence
    return evidence
