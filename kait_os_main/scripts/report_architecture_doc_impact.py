#!/usr/bin/env python3
"""Report manifest-owned architecture documents impacted by changed repo paths.

Read-only helper. It never edits documentation and never claims semantic drift.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .architecture_docs_contract import (
        is_architecture_owner_candidate,
        is_supported_repo_path,
        load_manifest,
        owner_impacts_for_paths,
        parse_ownership_rules,
    )
else:
    from architecture_docs_contract import (
        is_architecture_owner_candidate,
        is_supported_repo_path,
        load_manifest,
        owner_impacts_for_paths,
        parse_ownership_rules,
    )


@dataclass(frozen=True)
class _GitChangeSet:
    paths: tuple[str, ...]
    removed_paths: frozenset[str]


def _parse_porcelain_status_z(output: str) -> _GitChangeSet:
    """Parse ``git status --porcelain=v1 -z`` without losing rename sources."""
    tokens = output.split("\0")
    paths: set[str] = set()
    removed_paths: set[str] = set()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if len(token) < 4 or token[2] != " ":
            raise RuntimeError(f"Unexpected git status record: {token!r}")

        status = token[:2]
        destination = token[3:]
        is_rename_or_copy = "R" in status or "C" in status
        if is_rename_or_copy:
            if index >= len(tokens) or not tokens[index]:
                raise RuntimeError(f"Missing git rename/copy source for: {token!r}")
            source = tokens[index]
            index += 1
            paths.add(destination)
            if "R" in status:
                paths.add(source)
                removed_paths.add(source)
            continue

        paths.add(destination)
        if "D" in status:
            removed_paths.add(destination)

    return _GitChangeSet(
        paths=tuple(sorted(paths)),
        removed_paths=frozenset(removed_paths),
    )


def _parse_name_status_z(output: str) -> _GitChangeSet:
    """Parse ``git diff --name-status -z`` and retain both sides of renames."""
    tokens = output.split("\0")
    paths: set[str] = set()
    removed_paths: set[str] = set()
    index = 0
    while index < len(tokens):
        status = tokens[index]
        index += 1
        if not status:
            continue

        if status.startswith(("R", "C")):
            if index + 1 >= len(tokens) or not tokens[index] or not tokens[index + 1]:
                raise RuntimeError(f"Malformed git rename/copy record: {status!r}")
            source = tokens[index]
            destination = tokens[index + 1]
            index += 2
            paths.add(destination)
            if status.startswith("R"):
                paths.add(source)
                removed_paths.add(source)
            continue

        if index >= len(tokens) or not tokens[index]:
            raise RuntimeError(f"Missing git path for status: {status!r}")
        path = tokens[index]
        index += 1
        paths.add(path)
        if status.startswith("D"):
            removed_paths.add(path)

    return _GitChangeSet(
        paths=tuple(sorted(paths)),
        removed_paths=frozenset(removed_paths),
    )


def _git_change_set(repo_root: Path, base_ref: str | None) -> _GitChangeSet:
    command = ["git", "-c", "core.quotePath=false"]
    if base_ref:
        command.extend(["diff", "--name-status", "-z", f"{base_ref}...HEAD"])
    else:
        command.extend(["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    result = subprocess.run(
        command,
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if base_ref:
        return _parse_name_status_z(result.stdout)
    return _parse_porcelain_status_z(result.stdout)


def _git_changed_paths(repo_root: Path, base_ref: str | None) -> tuple[str, ...]:
    return _git_change_set(repo_root, base_ref).paths


def _configure_utf8_stdout() -> None:
    """Keep non-ASCII repo paths intact when stdout is piped on Windows."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="backslashreplace")


def _document_routes_for_path(changed_path: str, rules) -> tuple[dict[str, str], ...]:
    routes: list[dict[str, str]] = []
    for rule in rules:
        if changed_path == rule.detail_doc:
            routes.append(
                {
                    "rule_id": rule.rule_id,
                    "role": "detail_doc",
                    "detail_doc": rule.detail_doc,
                }
            )
        if changed_path in rule.reference_docs:
            routes.append(
                {
                    "rule_id": rule.rule_id,
                    "role": "reference_doc",
                    "detail_doc": rule.detail_doc,
                }
            )
    return tuple(sorted(routes, key=lambda route: (route["rule_id"], route["role"])))


def _classify_impact(
    impact,
    document_routes: tuple[dict[str, str], ...],
    *,
    path_removed: bool = False,
) -> str:
    if impact.owner_rule_ids:
        return "owned_path"
    route_roles = {route["role"] for route in document_routes}
    if route_roles == {"reference_doc"}:
        return "registered_reference_doc"
    if route_roles == {"detail_doc"}:
        return "registered_detail_doc"
    if route_roles:
        return "registered_architecture_doc"
    if not is_architecture_owner_candidate(impact.changed_path):
        return "outside_code_owner_scope"
    if is_supported_repo_path(impact.changed_path) and path_removed:
        return "removed_unowned_path"
    if is_supported_repo_path(impact.changed_path):
        return "unowned_code_path"
    return "outside_code_owner_scope"


def _build_payload(
    impacts,
    rules,
    *,
    repo_root: Path | None = None,
    removed_paths: frozenset[str] = frozenset(),
) -> dict:
    impact_rows: list[dict[str, object]] = []
    for impact in impacts:
        document_routes = _document_routes_for_path(impact.changed_path, rules)
        path_removed = impact.changed_path in removed_paths and (
            repo_root is None or not (repo_root / impact.changed_path).exists()
        )
        classification = _classify_impact(
            impact,
            document_routes,
            path_removed=path_removed,
        )
        required_docs = set(impact.required_docs)
        for route in document_routes:
            required_docs.add(impact.changed_path)
            required_docs.add(route["detail_doc"])
        impact_rows.append(
            {
                "changed_path": impact.changed_path,
                "classification": classification,
                "owner_rule_ids": list(impact.owner_rule_ids),
                "document_routes": list(document_routes),
                "required_docs": sorted(required_docs),
            }
        )

    return {
        "changed_path_count": len(impact_rows),
        "impacts": impact_rows,
        "unowned_paths": [
            row["changed_path"]
            for row in impact_rows
            if row["classification"] == "unowned_code_path"
        ],
        "semantics": (
            "Routing report only. Owned code paths route to owner/detail/reference review. "
            "Registered non-owner reference documents remain review routes, not owned paths. "
            "Only supported code/runtime paths without an owner are release HOLD candidates."
        ),
    }


def _report_exit_code(payload: dict, *, fail_on_unowned: bool) -> int:
    if fail_on_unowned and payload.get("unowned_paths"):
        return 1
    return 0

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*", help="Explicit repo-relative changed paths")
    parser.add_argument("--base-ref", help="Report git changes from BASE...HEAD")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument(
        "--fail-on-unowned",
        action="store_true",
        help="Return a non-zero exit code when active changed code/runtime paths have no owner",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "KAIT DOCS" / "0. 아키텍처" / "ARCHITECTURE_DOCS_MANIFEST.json"
    manifest = load_manifest(manifest_path)
    rules = parse_ownership_rules(manifest)

    git_changes = _git_change_set(repo_root, args.base_ref)
    changed_paths = tuple(args.paths) if args.paths else git_changes.paths
    impacts = owner_impacts_for_paths(changed_paths, rules)

    payload = _build_payload(
        impacts,
        rules,
        repo_root=repo_root,
        removed_paths=git_changes.removed_paths,
    )

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return _report_exit_code(payload, fail_on_unowned=args.fail_on_unowned)

    print("Architecture docs impact report")
    print(f"- Changed paths: {len(impacts)}")
    for row in payload["impacts"]:
        owners = ", ".join(row["owner_rule_ids"])
        if not owners:
            owners = "UNOWNED" if row["classification"] == "unowned_code_path" else "N/A"
        print(f"- {row['changed_path']}")
        print(f"  classification: {row['classification']}")
        print(f"  owners: {owners}")
        for route in row["document_routes"]:
            print(f"  route: {route['rule_id']} ({route['role']})")
        for doc in row["required_docs"]:
            print(f"  review: {doc}")
    if payload["unowned_paths"]:
        print("- Unowned changed paths require an explicit owner decision; no fallback owner was assigned.")
    print(f"- {payload['semantics']}")
    return _report_exit_code(payload, fail_on_unowned=args.fail_on_unowned)


if __name__ == "__main__":
    _configure_utf8_stdout()
    sys.exit(main())
