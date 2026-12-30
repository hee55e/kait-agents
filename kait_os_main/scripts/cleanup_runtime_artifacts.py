"""Clean bounded KAIT runtime artifacts under .kait-runtime.

This command is intentionally conservative: filesystem snapshots are report-only,
current/latest trace aliases are protected, and live WSL logs are skipped when
the WSL state file points at running processes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from kait_os_main.core.config import Config
from kait_os_main.services.runtime.artifact_cleanup import (
    ALL_RUNTIME_CLEANUP_FAMILIES,
    DEFAULT_RUNTIME_CLEANUP_FAMILIES,
    build_runtime_artifact_cleanup_policy,
    cleanup_runtime_artifacts,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", help="Repository root. Defaults to KAIT_ROOT or cwd.")
    parser.add_argument(
        "--family",
        action="append",
        choices=ALL_RUNTIME_CLEANUP_FAMILIES,
        help="Runtime artifact family to clean. Repeat to select multiple families.",
    )
    parser.add_argument(
        "--protect-file",
        action="append",
        default=[],
        help="Absolute or relative file path that must not be removed.",
    )
    parser.add_argument("--apply", action="store_true", help="Actually delete selected expired artifacts.")
    parser.add_argument("--json", action="store_true", help="Print the full JSON report.")
    return parser


def _print_human_summary(report: dict[str, object]) -> None:
    mode = "apply" if not report.get("dry_run") else "dry-run"
    print(
        "runtime cleanup {mode}: planned={planned} deleted={deleted} freed_mb={freed:.2f}".format(
            mode=mode,
            planned=sum(
                int((family_report or {}).get("planned_count") or 0)
                for family_report in (report.get("families") or {}).values()  # type: ignore[union-attr]
                if isinstance(family_report, dict)
            ),
            deleted=int(report.get("total_deleted_count") or 0),
            freed=(int(report.get("total_freed_bytes") or 0) / 1024 / 1024),
        )
    )
    families = report.get("families") if isinstance(report.get("families"), dict) else {}
    for family, family_report in families.items():
        if not isinstance(family_report, dict):
            continue
        planned = int(family_report.get("planned_count") or 0)
        deleted = int(family_report.get("deleted_count") or 0)
        freed_mb = int(family_report.get("freed_bytes") or 0) / 1024 / 1024
        status = family_report.get("status") or "ok"
        print(f"- {family}: status={status} planned={planned} deleted={deleted} freed_mb={freed_mb:.2f}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not Config.RUNTIME_ARTIFACT_CLEANUP_ENABLED and args.apply:
        parser.error("RUNTIME_ARTIFACT_CLEANUP_ENABLED=false blocks apply mode")

    policy = build_runtime_artifact_cleanup_policy(
        root=args.root,
        dry_run=not bool(args.apply),
        families=tuple(args.family or DEFAULT_RUNTIME_CLEANUP_FAMILIES),
        protect_files=[Path(path) for path in args.protect_file or []],
    )
    report = cleanup_runtime_artifacts(policy)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        _print_human_summary(report)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
