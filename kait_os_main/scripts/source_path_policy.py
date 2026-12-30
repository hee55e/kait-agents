from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKBENCH_ROOT = PROJECT_ROOT / "workbench"

RUNTIME_GENERATED_PATH_PREFIXES = (
    "kait_os_main/.kait-runtime/",
    "kait_os_main/chroma_data/",
    "kait_os_main/files/",
    "kait_os_main/mcp_state/",
    "kait_os_main/recordings/",
    "kait_os_main/tmp/",
    "kait_os_main/user_data/",
)


def is_runtime_generated_path(path: Path | str, *, project_root: Path = PROJECT_ROOT) -> bool:
    """Return whether a repo path is runtime/user material rather than source."""
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            rel_path = candidate.resolve().relative_to(project_root.resolve()).as_posix()
        except ValueError:
            parts = candidate.parts
            try:
                source_root_index = parts.index("kait_os_main")
            except ValueError:
                return False
            rel_path = Path(*parts[source_root_index:]).as_posix()
    else:
        rel_path = candidate.as_posix().lstrip("./")
    normalized = rel_path.rstrip("/") + ("/" if rel_path else "")
    return any(normalized.startswith(prefix) for prefix in RUNTIME_GENERATED_PATH_PREFIXES)

DEFAULT_IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".kait-runtime",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".svn",
        ".venv",
        ".venv_wsl",
        "__pycache__",
        "build",
        "debug_tool_execution_handlers_diff",
        "dist",
        "node_modules",
        "reports",
        "tmp",
        "validate_cases",
        "validate_qa",
        "venv",
        "site-packages",
        "vendor",
        "venvs",
    }
)


def prune_dirnames(
    dirnames: list[str],
    *,
    ignored_dir_names: frozenset[str] = DEFAULT_IGNORED_DIR_NAMES,
) -> list[str]:
    dirnames[:] = [dirname for dirname in dirnames if dirname not in ignored_dir_names]
    return dirnames


def iter_source_files(
    root: Path,
    *,
    suffixes: frozenset[str],
    ignored_dir_names: frozenset[str] = DEFAULT_IGNORED_DIR_NAMES,
) -> Iterator[Path]:
    if root.is_file():
        if (
            root.suffix in suffixes
            and not any(part in ignored_dir_names for part in root.parts)
            and not is_runtime_generated_path(root)
        ):
            yield root
        return

    for dirpath, dirnames, filenames in os.walk(root):
        prune_dirnames(dirnames, ignored_dir_names=ignored_dir_names)
        base = Path(dirpath)
        for filename in filenames:
            path = base / filename
            if path.suffix in suffixes and not is_runtime_generated_path(path):
                yield path


def iter_python_files(
    root: Path,
    *,
    ignored_dir_names: frozenset[str] = DEFAULT_IGNORED_DIR_NAMES,
) -> Iterator[Path]:
    yield from iter_source_files(root, suffixes=frozenset({".py"}), ignored_dir_names=ignored_dir_names)


def read_source_text(path: Path) -> str:
    # Try a small ordered set of encodings first; fall back to a replacement decode
    # so discovery/static-analysis scans do not explode on non-UTF8 fixture files.
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "cp949", "euc-kr", "big5", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
