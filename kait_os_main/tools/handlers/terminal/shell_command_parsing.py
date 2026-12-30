from __future__ import annotations

import os
import shlex


_WINDOWS_EXECUTABLE_SUFFIXES = frozenset({".exe", ".cmd", ".bat", ".com", ".ps1"})


def normalize_command_name(token: str) -> str:
    raw = str(token or "").strip().strip("\"'")
    if not raw:
        return ""
    basename = os.path.basename(raw).lower()
    stem, ext = os.path.splitext(basename)
    if stem and ext in _WINDOWS_EXECUTABLE_SUFFIXES:
        return stem
    return basename


def tokenize_command(command: str) -> list[str]:
    text = str(command or "").strip()
    if not text:
        return []
    for posix in (True, False):
        try:
            return shlex.split(text, posix=posix)
        except ValueError:
            continue
    return text.split()
