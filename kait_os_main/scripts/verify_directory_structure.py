"""Verify drift between directory_structure.md and critical repository paths.

SSOT NOTICE:
- This tracked script (`kait_os_main/scripts/verify_directory_structure.py`) is the
  single source of truth for directory-structure verification.
- Any ignored/local copies (e.g. under `workbench/`) are convenience mirrors only.

Usage (Windows):
  python kait_os_main/scripts/verify_directory_structure.py --root D:/workspace/kait
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

CRITICAL_PATHS = [
    "kait_os_main",
    "kait_os_main/core",
    "kait_os_main/tools",
    "kait_os_main/run.py",
    "structure_generator.py",
    "README.md",
    "Makefile",
]

TREE_LINE_RE = re.compile(r"^(?P<prefix>(?:│   |    )*)(?:├── |└── )(?P<name>.+)$")


def extract_tree_block(md_text: str) -> list[str]:
    lines = md_text.splitlines()
    in_block = False
    tree_lines: list[str] = []

    for line in lines:
        if line.strip().startswith("```bash") and not in_block:
            in_block = True
            continue
        if line.strip() == "```" and in_block:
            break
        if in_block:
            tree_lines.append(line.rstrip())

    if not tree_lines:
        raise ValueError("Could not find ```bash tree block in markdown file.")

    return tree_lines


def parse_tree_paths(tree_lines: list[str]) -> set[str]:
    stack: dict[int, str] = {}
    parsed: set[str] = set()

    for idx, line in enumerate(tree_lines):
        stripped = line.strip()
        if not stripped:
            continue

        if idx == 0 and stripped.endswith("/"):
            stack[0] = stripped.rstrip("/")
            continue

        match = TREE_LINE_RE.match(line)
        if not match:
            continue

        prefix = match.group("prefix")
        level = len(prefix) // 4 + 1
        name = match.group("name")
        clean_name = name.rstrip("/")

        stack[level] = clean_name
        deeper_levels = [k for k in stack.keys() if k > level]
        for k in deeper_levels:
            del stack[k]

        parts = [stack[i] for i in sorted(stack.keys()) if i != 0]
        if parts:
            parsed.add("/".join(parts))

    return parsed


def verify_paths(root: Path, markdown_path: Path) -> int:
    if not markdown_path.exists():
        print(f"[FAIL] Missing markdown file: {markdown_path}")
        return 2

    md_text = markdown_path.read_text(encoding="utf-8")
    tree_lines = extract_tree_block(md_text)
    documented_paths = parse_tree_paths(tree_lines)

    missing_in_fs: list[str] = []
    missing_in_md: list[str] = []

    for rel in CRITICAL_PATHS:
        fs_exists = (root / rel).exists()
        doc_exists = rel in documented_paths

        if not fs_exists:
            missing_in_fs.append(rel)
        if not doc_exists:
            missing_in_md.append(rel)

    print("[VERIFY] directory_structure.md drift check")
    print(f"- Root: {root}")
    print(f"- Markdown: {markdown_path}")
    print(f"- Critical paths checked: {len(CRITICAL_PATHS)}")

    if missing_in_fs:
        print("\n[FAIL] Paths missing in filesystem:")
        for p in missing_in_fs:
            print(f"  - {p}")

    if missing_in_md:
        print("\n[FAIL] Paths missing in markdown tree:")
        for p in missing_in_md:
            print(f"  - {p}")

    if missing_in_fs or missing_in_md:
        return 1

    print("\n[PASS] No critical-path drift detected.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify directory_structure.md drift against critical paths")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root directory")
    parser.add_argument(
        "--markdown",
        type=Path,
        default=Path("directory_structure.md"),
        help="Path to markdown structure file (default: directory_structure.md)",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    markdown = args.markdown if args.markdown.is_absolute() else (root / args.markdown)
    code = verify_paths(root, markdown)
    sys.exit(code)


if __name__ == "__main__":
    main()
