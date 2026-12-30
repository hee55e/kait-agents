#!/usr/bin/env python3
"""Validate the bounded built-in ContextBuilder manifest inventory against docs.

Runtime discovery remains owned by ``FilterRegistry`` and execution/activation remains
owned by ``ContextBuilderOrderingMixin``. This script only normalizes built-in
``manifest.json`` declarations into a deterministic documentation inventory.
Dynamic database ``sandbox_*`` / ``custom_*`` rows are intentionally out of scope.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from pydantic import ValidationError


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.schemas.filter_manifest import FilterManifest  # noqa: E402


CONTEXT_FILTER_CATALOG_DOC = Path("KAIT DOCS/KAIT_CONTEXT_BUILDER_ARCHITECTURE.md")
CONTEXT_FILTER_MANIFEST_ROOT = Path("kait_os_main/core/context/filters")
CONTEXT_FILTER_CATALOG_START = "<!-- BEGIN GENERATED CONTEXT FILTER CATALOG -->"
CONTEXT_FILTER_CATALOG_END = "<!-- END GENERATED CONTEXT FILTER CATALOG -->"
CONTEXT_FILTER_OUTPUT_ORDER = (
    "system_prompt_parts",
    "history_parts",
    "user_prompt_parts",
    "late_context_parts",
)


class ContextFilterCatalogError(ValueError):
    """Raised when the bounded built-in manifest inventory is invalid."""


@dataclass(frozen=True)
class ContextFilterCatalogEntry:
    filter_type: str
    output_type: str
    variant: str
    manifest_path: str
    dependencies: tuple[str, ...]
    apply_signature: str
    cache_scope: str | None


def _resolve_variant(relative_manifest_path: Path) -> str:
    parts = relative_manifest_path.parts[:-1]
    if "sandbox" in parts:
        return "sandbox"
    if "custom" in parts:
        return "custom"
    if "base" in parts:
        return "base"
    raise ContextFilterCatalogError(
        "Context-filter manifest path has no supported variant segment "
        f"(base/custom/sandbox): {relative_manifest_path.as_posix()}"
    )


def load_context_filter_catalog(repo_root: Path) -> tuple[ContextFilterCatalogEntry, ...]:
    manifest_root = repo_root / CONTEXT_FILTER_MANIFEST_ROOT
    manifest_paths = sorted(manifest_root.rglob("manifest.json"), key=lambda path: path.as_posix())
    lane_order = {lane: index for index, lane in enumerate(CONTEXT_FILTER_OUTPUT_ORDER)}
    seen_filter_types: dict[str, str] = {}
    entries: list[ContextFilterCatalogEntry] = []

    for manifest_path in manifest_paths:
        repository_path = manifest_path.relative_to(repo_root).as_posix()
        relative_manifest_path = manifest_path.relative_to(manifest_root)
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = FilterManifest.model_validate(raw)
        except (OSError, UnicodeError, json.JSONDecodeError, ValidationError) as exc:
            raise ContextFilterCatalogError(
                f"Invalid context-filter manifest contract at {repository_path}: {exc}"
            ) from exc

        if manifest.output_type not in lane_order:
            raise ContextFilterCatalogError(
                "Context-filter manifest output_type is outside the documented "
                f"ContextBuilder lanes: {repository_path} -> {manifest.output_type}"
            )
        previous_path = seen_filter_types.get(manifest.filter_type)
        if previous_path is not None:
            raise ContextFilterCatalogError(
                "Duplicate context-filter manifest filter_type "
                f"{manifest.filter_type!r}: {previous_path}, {repository_path}"
            )
        seen_filter_types[manifest.filter_type] = repository_path

        entries.append(
            ContextFilterCatalogEntry(
                filter_type=manifest.filter_type,
                output_type=manifest.output_type,
                variant=_resolve_variant(relative_manifest_path),
                manifest_path=repository_path,
                dependencies=tuple(manifest.dependencies),
                apply_signature=manifest.apply_signature.type,
                cache_scope=manifest.caching.cache_scope,
            )
        )

    entries.sort(key=lambda entry: (lane_order[entry.output_type], entry.filter_type))
    return tuple(entries)


def _markdown_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def render_context_filter_catalog_block(
    entries: Iterable[ContextFilterCatalogEntry],
) -> str:
    resolved_entries = tuple(entries)
    lines = [
        CONTEXT_FILTER_CATALOG_START,
        "Generated from built-in `core/context/filters/**/manifest.json` declarations. "
        "Dynamic database `sandbox_*` / `custom_*` rows are excluded.",
        "",
    ]

    for output_type in CONTEXT_FILTER_OUTPUT_ORDER:
        lane_entries = [entry for entry in resolved_entries if entry.output_type == output_type]
        lines.extend(
            [
                f"#### `{output_type}` ({len(lane_entries)})",
                "",
                "| Filter type | Variant | Manifest path | Dependencies | Apply signature | Cache scope |",
                "|---|---|---|---|---|---|",
            ]
        )
        for entry in lane_entries:
            dependencies = ", ".join(entry.dependencies) if entry.dependencies else "—"
            cache_scope = entry.cache_scope or "—"
            lines.append(
                "| "
                f"`{_markdown_cell(entry.filter_type)}` | "
                f"`{_markdown_cell(entry.variant)}` | "
                f"`{_markdown_cell(entry.manifest_path)}` | "
                f"{_markdown_cell(dependencies)} | "
                f"`{_markdown_cell(entry.apply_signature)}` | "
                f"`{_markdown_cell(cache_scope)}` |"
            )
        lines.append("")

    lines.append(CONTEXT_FILTER_CATALOG_END)
    return "\n".join(lines)


def extract_context_filter_catalog_block(document: str) -> str:
    start_count = document.count(CONTEXT_FILTER_CATALOG_START)
    end_count = document.count(CONTEXT_FILTER_CATALOG_END)
    if start_count != 1 or end_count != 1:
        raise ContextFilterCatalogError(
            "Architecture document must contain exactly one filter-catalog marker pair"
        )

    start = document.index(CONTEXT_FILTER_CATALOG_START)
    end = document.index(CONTEXT_FILTER_CATALOG_END)
    if end < start:
        raise ContextFilterCatalogError(
            "Architecture document filter-catalog end marker must follow the start marker"
        )
    end += len(CONTEXT_FILTER_CATALOG_END)
    return document[start:end]


def _replace_context_filter_catalog_block(document: str, rendered_block: str) -> str:
    current_block = extract_context_filter_catalog_block(document)
    return document.replace(current_block, rendered_block, 1)


def validate_repository_context_filter_catalog(repo_root: Path) -> list[str]:
    try:
        entries = load_context_filter_catalog(repo_root)
    except ContextFilterCatalogError as exc:
        return [str(exc)]

    doc_path = repo_root / CONTEXT_FILTER_CATALOG_DOC
    if not doc_path.is_file():
        return [f"ContextBuilder architecture document not found: {CONTEXT_FILTER_CATALOG_DOC}"]

    try:
        actual = extract_context_filter_catalog_block(doc_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ContextFilterCatalogError) as exc:
        return [str(exc)]

    expected = render_context_filter_catalog_block(entries)
    if actual != expected:
        return [
            "ContextBuilder architecture filter catalog drift detected; run "
            "`python kait_os_main/scripts/context_filter_catalog_contract.py --write`"
        ]
    return []


def write_repository_context_filter_catalog(repo_root: Path) -> dict[str, int]:
    entries = load_context_filter_catalog(repo_root)
    doc_path = repo_root / CONTEXT_FILTER_CATALOG_DOC
    source = doc_path.read_text(encoding="utf-8")
    updated = _replace_context_filter_catalog_block(
        source,
        render_context_filter_catalog_block(entries),
    )
    doc_path.write_text(updated, encoding="utf-8", newline="\n")
    return {
        "filters": len(entries),
        "lanes": len(CONTEXT_FILTER_OUTPUT_ORDER),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate or refresh the bounded ContextBuilder manifest inventory in architecture docs."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Refresh only the marked architecture-document inventory block.",
    )
    args = parser.parse_args()

    if args.write:
        try:
            counts = write_repository_context_filter_catalog(REPO_ROOT)
        except (OSError, UnicodeError, ContextFilterCatalogError) as exc:
            print("ContextBuilder filter catalog contract: FAILED")
            print(f"- {exc}")
            return 1
        print("ContextBuilder filter catalog updated")
        print(f"- Built-in manifest filters: {counts['filters']}")
        print(f"- Documented lanes: {counts['lanes']}")
        return 0

    errors = validate_repository_context_filter_catalog(REPO_ROOT)
    if errors:
        print("ContextBuilder filter catalog contract: FAILED")
        for error in errors:
            print(f"- {error}")
        return 1

    entries = load_context_filter_catalog(REPO_ROOT)
    print("ContextBuilder filter catalog contract: OK")
    print(f"- Built-in manifest filters: {len(entries)}")
    print(f"- Documented lanes: {len(CONTEXT_FILTER_OUTPUT_ORDER)}")
    print(f"- Architecture document: {CONTEXT_FILTER_CATALOG_DOC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
