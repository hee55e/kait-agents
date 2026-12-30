#!/usr/bin/env python3
"""Backend quality gate for root-cause, SSOT/SRP-oriented changes.

This script enforces the automatable part of the owner's backend quality
contract. It is intentionally baseline-aware: existing oversized files or
legacy type holes are not fixed by this gate, but new or increased debt is
blocked unless an explicit local allow marker with a reason is present.

Line count is not a whitespace-golf target. Crossing or growing beyond the
budget means the file must enter SRP review mode: inspect owner boundaries,
consider structural extraction, and only then decide whether the current slice
should split the file or park a named structural follow-up.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.scripts.source_path_policy import (  # noqa: E402
    is_runtime_generated_path,
    iter_python_files,
    read_source_text,
)

BACKEND_ROOT = "kait_os_main"
DEFAULT_MAX_LINES = 1000
SOFT_LINE_BUDGET = 500
ALLOW_ANY_MARKER = "quality-gate: allow-any because="
ALLOW_DEEPCOPY_MARKER = "quality-gate: allow-deepcopy because="
ALLOW_HARDCODED_PATH_MARKER = "quality-gate: allow-hardcoded-path because="
SRP_REVIEW_MARKER = "quality-gate: srp-review because="
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"\b[A-Za-z]:[\\/]")
_POSIX_USER_PATH_RE = re.compile(r'(^|\s)/(Users|home)/[^\s\'\"]+')


@dataclass(frozen=True)
class QualityIssue:
    path: str
    rule: str
    message: str
    severity: str = "error"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _repo_relative(repo_root: Path, path: Path) -> str:
    return path.resolve().relative_to(repo_root.resolve()).as_posix()


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        text=True,
        # Git emits UTF-8 paths/sources; the Windows default codec (cp949) raises on
        # Korean doc paths and silently drops the HEAD baseline for changed files.
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


def _read_head_source(repo_root: Path, rel_path: str) -> str | None:
    result = _run_git(repo_root, ["show", f"HEAD:{rel_path}"])
    if result.returncode != 0:
        return None
    return result.stdout


def _changed_backend_python_files(repo_root: Path) -> list[Path]:
    changed = _run_git(repo_root, ["diff", "--name-only", "--diff-filter=ACMRT", "HEAD", "--", BACKEND_ROOT])
    untracked = _run_git(repo_root, ["ls-files", "--others", "--exclude-standard", "--", BACKEND_ROOT])
    rel_paths = set(changed.stdout.splitlines()) | set(untracked.stdout.splitlines())
    return [repo_root / rel for rel in sorted(rel_paths) if rel.endswith(".py") and (repo_root / rel).exists()]


def _all_backend_python_files(repo_root: Path) -> list[Path]:
    return list(iter_python_files(repo_root / BACKEND_ROOT))


def _is_excluded(rel_path: str, *, include_tests: bool, include_scripts: bool) -> bool:
    if is_runtime_generated_path(rel_path):
        return True
    if rel_path.startswith("kait_os_main/tests/"):
        return not include_tests
    if rel_path.startswith("kait_os_main/scripts/"):
        return not include_scripts
    return False


def _has_reasoned_marker(source: str, marker: str) -> bool:
    for line in source.splitlines():
        if marker not in line:
            continue
        reason = line.split(marker, 1)[1].strip()
        if reason:
            return True
    return False


class _DebtCounter(ast.NodeVisitor):
    def __init__(self) -> None:
        self.any_count = 0
        self.deepcopy_count = 0
        self.hardcoded_path_count = 0

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == "Any":
            self.any_count += 1
        if node.id == "deepcopy":
            self.deepcopy_count += 1
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "Any":
            self.any_count += 1
        if node.attr == "deepcopy":
            self.deepcopy_count += 1
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name == "Any":
                self.any_count += 1
            if node.module == "copy" and alias.name == "deepcopy":
                self.deepcopy_count += 1
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and _looks_like_local_absolute_path(node.value):
            self.hardcoded_path_count += 1
        self.generic_visit(node)


def _looks_like_local_absolute_path(value: str) -> bool:
    return bool(_WINDOWS_ABSOLUTE_PATH_RE.search(value) or _POSIX_USER_PATH_RE.search(value))


def _count_debt(source: str, *, filename: str) -> tuple[_DebtCounter | None, str | None]:
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return None, f"Python syntax error: {exc}"
    counter = _DebtCounter()
    counter.visit(tree)
    return counter, None


def _line_count(source: str) -> int:
    if not source:
        return 0
    return len(source.splitlines())


def validate_sources(
    *,
    rel_path: str,
    current_source: str,
    baseline_source: str | None,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[QualityIssue]:
    issues: list[QualityIssue] = []
    baseline = baseline_source or ""
    current_lines = _line_count(current_source)
    baseline_lines = _line_count(baseline)

    line_growth = current_lines > baseline_lines
    if line_growth and current_lines > max_lines and not _has_reasoned_marker(current_source, SRP_REVIEW_MARKER):
        issues.append(
            QualityIssue(
                rel_path,
                "srp-review-required",
                f"{current_lines} lines exceeds hard budget {max_lines} and grew from baseline={baseline_lines}; "
                "do not whitespace-golf. Enter SRP review mode: verify owner boundary, extract responsibility if this "
                f"slice owns it, or add '{SRP_REVIEW_MARKER}<reason + follow-up owner>' only after documenting why "
                "structural split is unsafe for this slice.",
            )
        )
    elif line_growth and current_lines > SOFT_LINE_BUDGET:
        issues.append(
            QualityIssue(
                rel_path,
                "srp-review-warning",
                f"{current_lines} lines is above soft budget {SOFT_LINE_BUDGET} and grew from baseline={baseline_lines}; "
                "review SRP/owner boundary before continuing. This is a structure signal, not a request to delete blank lines.",
                severity="warning",
            )
        )

    current_counter, current_error = _count_debt(current_source, filename=rel_path)
    if current_error or current_counter is None:
        issues.append(QualityIssue(rel_path, "syntax", current_error or "Python syntax error"))
        return issues

    baseline_counter, baseline_error = _count_debt(baseline, filename=f"HEAD:{rel_path}")
    if baseline_error or baseline_counter is None:
        baseline_counter = _DebtCounter()

    if current_counter.any_count > baseline_counter.any_count and not _has_reasoned_marker(current_source, ALLOW_ANY_MARKER):
        issues.append(
            QualityIssue(
                rel_path,
                "no-new-any",
                f"Any usage increased {baseline_counter.any_count}->{current_counter.any_count}; "
                f"use precise types or add '{ALLOW_ANY_MARKER}<reason>' only for a real boundary",
            )
        )

    if current_counter.deepcopy_count > baseline_counter.deepcopy_count and not _has_reasoned_marker(
        current_source, ALLOW_DEEPCOPY_MARKER
    ):
        issues.append(
            QualityIssue(
                rel_path,
                "no-new-deepcopy",
                f"deepcopy usage increased {baseline_counter.deepcopy_count}->{current_counter.deepcopy_count}; "
                f"prefer ownership/immutability/narrow copy or add '{ALLOW_DEEPCOPY_MARKER}<reason>'",
            )
        )

    if current_counter.hardcoded_path_count > baseline_counter.hardcoded_path_count and not _has_reasoned_marker(
        current_source, ALLOW_HARDCODED_PATH_MARKER
    ):
        issues.append(
            QualityIssue(
                rel_path,
                "no-local-absolute-path",
                f"local absolute path literals increased {baseline_counter.hardcoded_path_count}->"
                f"{current_counter.hardcoded_path_count}; use runtime mounts/config or add "
                f"'{ALLOW_HARDCODED_PATH_MARKER}<reason>'",
            )
        )

    return issues


def validate_paths(
    repo_root: Path,
    paths: list[Path],
    *,
    include_tests: bool = False,
    include_scripts: bool = False,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[QualityIssue]:
    issues: list[QualityIssue] = []
    for path in paths:
        if path.suffix != ".py" or not path.exists():
            continue
        rel_path = _repo_relative(repo_root, path)
        if not rel_path.startswith(f"{BACKEND_ROOT}/"):
            continue
        if _is_excluded(rel_path, include_tests=include_tests, include_scripts=include_scripts):
            continue
        current_source = read_source_text(path)
        baseline_source = _read_head_source(repo_root, rel_path)
        issues.extend(
            validate_sources(
                rel_path=rel_path,
                current_source=current_source,
                baseline_source=baseline_source,
                max_lines=max_lines,
            )
        )
    return issues


def _format_issues(issues: list[QualityIssue], *, severity: str) -> str:
    selected = [issue for issue in issues if issue.severity == severity]
    return "\n".join(f"- {issue.path} [{issue.rule}] {issue.message}" for issue in selected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate backend quality gate invariants.")
    parser.add_argument("paths", nargs="*", help="Optional repo-relative paths to validate instead of changed files.")
    parser.add_argument("--all", action="store_true", help="Scan all backend Python files with baseline-aware checks.")
    parser.add_argument("--include-tests", action="store_true", help="Include kait_os_main/tests Python files.")
    parser.add_argument("--include-scripts", action="store_true", help="Include kait_os_main/scripts Python files.")
    parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help="Hard line budget that triggers SRP review mode for changed files.",
    )
    args = parser.parse_args(argv)

    repo_root = _repo_root()
    if args.paths:
        paths = [repo_root / path for path in args.paths]
    elif args.all:
        paths = _all_backend_python_files(repo_root)
    else:
        paths = _changed_backend_python_files(repo_root)

    issues = validate_paths(
        repo_root,
        paths,
        include_tests=args.include_tests,
        include_scripts=args.include_scripts,
        max_lines=args.max_lines,
    )
    warnings = _format_issues(issues, severity="warning")
    errors = _format_issues(issues, severity="error")

    if warnings:
        print("Backend quality gate warnings:\n" + warnings, file=sys.stderr)
    if errors:
        print("Backend quality gate failed:\n" + errors, file=sys.stderr)
        return 1

    checked = len(paths)
    print(f"Backend quality gate passed ({checked} candidate file(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
