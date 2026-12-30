"""Mechanical inert-text classification shared by quarantine intake and admission.

One gate, two callers: external quarantine intake decides what may be deposited
as inert data, and model admission decides what a non-distribution package may
carry besides its portable marker. Both must agree, otherwise a package could
be promoted as inert and then rejected (or worse, admitted with resources the
owner never reviewed).
"""

from __future__ import annotations

from pathlib import PurePosixPath

# Inert, non-executable text formats. Anything else fails closed.
INERT_TEXT_SUFFIXES = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".rst",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".csv",
        ".tsv",
    }
)
# Known active/executable/opaque formats. Rejected with a specific code so the
# owner can tell "this ships code" apart from "this format is unrecognized".
ACTIVE_SUFFIXES = frozenset(
    {
        ".py", ".pyc", ".pyo", ".pyw", ".pyz",
        ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte",
        ".sh", ".bash", ".zsh", ".fish", ".ksh", ".ps1", ".psm1", ".psd1",
        ".bat", ".cmd", ".com", ".exe", ".dll", ".so", ".dylib", ".bin",
        ".o", ".a", ".lib", ".class", ".jar", ".wasm", ".whl", ".egg",
        ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst",
        ".pkl", ".pickle", ".joblib", ".pt", ".pth", ".onnx", ".h5", ".safetensors",
        ".html", ".htm", ".xhtml", ".svg", ".xml", ".xsl", ".xslt",
        ".php", ".rb", ".pl", ".pm", ".lua", ".r", ".jl", ".go", ".rs",
        ".java", ".cs", ".c", ".h", ".cpp", ".hpp", ".ipynb",
        ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".scr", ".msi", ".msp",
        ".lnk", ".url", ".reg", ".scpt", ".app", ".dmg", ".pkg", ".deb", ".rpm",
    }
)


def classify_member(relative: str, payload: bytes) -> tuple[bool, str | None]:
    """Return ``(is_inert_text, blocking_reason)`` for one package member."""
    suffix = PurePosixPath(relative).suffix.lower()
    if suffix in ACTIVE_SUFFIXES:
        return False, "non_inert_file_type"
    if suffix not in INERT_TEXT_SUFFIXES:
        return False, "unknown_file_type"
    if b"\x00" in payload:
        return False, "non_text_content"
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        return False, "non_text_content"
    return True, None


def text_hazards(text: str) -> tuple[str, ...]:
    hazards: list[str] = []
    if "!`" in text or "```!" in text:
        hazards.append("contains_shell_markers")
    if "<script" in text.casefold():
        hazards.append("embedded_script_markup")
    return tuple(hazards)


__all__ = ["ACTIVE_SUFFIXES", "INERT_TEXT_SUFFIXES", "classify_member", "text_hazards"]
