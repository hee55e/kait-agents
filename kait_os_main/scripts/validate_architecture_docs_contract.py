#!/usr/bin/env python3
"""
Architecture Docs Contract Validator

검증 항목:
1) canonical architecture 문서 존재
2) 상세 문서(detail_doc) 및 reference_docs 존재
3) 모든 ownership rule의 ownership_reason 존재
4) 소유 코드 경로(owned_paths) 존재
5) owned_paths 중복 소유 및 명시적 excluded_paths carve-out 없는 cross-rule prefix overlap 금지;
   각 exclusion은 정확히 한 개의 다른 effective owner로 이관
6) canonical map 문서들에 기재된 supported repo-prefix 코드 경로는 존재하며 manifest owner와 1:1 매핑
7) canonical architecture verification matrix에 기재된 test 경로 존재
8) SSOT ratchet known active surfaces는 manifest owner와 1:1 매핑
"""

from __future__ import annotations

import sys
from pathlib import Path

from architecture_docs_contract import (
    iter_verification_matrix_test_paths,
    load_manifest,
    normalize_repo_path,
    owned_path_matches,
    owners_for,
    parse_ownership_rules,

    validate_accountable_institution_join,
    validate_canonical_map_docs,
    validate_documentary_institution_projections,
    validate_excluded_path_replacement_owners,
    validate_owner_surface_statuses,
    validate_reference_institution_routes,
)

_REQUIRED_RATCHET_OWNER_SURFACES = (
    # SSOT_Ratchet_Patch_Spec.md explicit targets.
    "kait_os_main/core/common/attachment_parsing_policy.py",
    "kait_os_main/core/common/registry_base.py",
    "kait_os_main/core/common/registry_base_parts",
    "kait_os_main/core/common/provider_registry_core.py",
    "kait_os_main/core/common/provider_registry_compat.py",
    "kait_os_main/core/common/registry_aliases.py",
    "kait_os_main/core/runtime/service_ports.py",
    "kait_os_main/core/runtime/ports",
    "kait_os_main/core/runtime/registry.py",
    "kait_os_main/services/runtime/service_ports_registry.py",
    "kait_os_main/routers/tools/utcp_tools.py",
    "kait_os_main/routers/tools/user_tools.py",
    "kait_os_main/services/tools/tool_executor_service.py",
    "kait_os_main/tools/tool_registry_loader.py",
    "kait_studio/src/components/chat",
    "kait_studio/src/components/connectors",
    # Follow-up evidence-map ratchets: current docs/reference surfaces already name these.
    "kait_os_main/db_models/corpus_search.py",
    "kait_os_main/core/execution/processor_router.py",
    "kait_os_main/crud/user/crud_user_tools.py",
    "kait_os_main/db_models/user_tools.py",
    "kait_os_main/schemas/user_tools.py",
    "kait_os_main/startup/prefetch.py",
    "kait_desktop/src/browser",
    "kait_desktop/src/preload.ts",
    "deploy/systemd",
    "deploy/scripts",
    "kait_studio/src/components/viewport/slots/browser",
)


def _as_repo_path(repo_root: Path, relative: str) -> Path:
    return repo_root / relative


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "KAIT DOCS" / "0. 아키텍처" / "ARCHITECTURE_DOCS_MANIFEST.json"
    manifest = load_manifest(manifest_path)

    errors: list[str] = []

    canonical_doc = manifest.get("canonical_architecture_doc")
    canonical_doc_source = ""
    if not canonical_doc:
        errors.append("Missing 'canonical_architecture_doc' in manifest")
    elif not isinstance(canonical_doc, str):
        errors.append("Invalid 'canonical_architecture_doc' in manifest")
    else:
        canonical_doc_path = _as_repo_path(repo_root, canonical_doc)
        if not canonical_doc_path.exists():
            errors.append(f"Canonical architecture doc not found: {canonical_doc}")
        else:
            canonical_doc_source = canonical_doc_path.read_text(encoding="utf-8")

    rules = manifest.get("ownership_rules")
    if not isinstance(rules, list) or not rules:
        errors.append("Missing or empty 'ownership_rules' in manifest")
        rules = []

    seen_rule_ids: set[str] = set()
    path_owner: dict[str, str] = {}
    owned_entries: list[tuple[str, str]] = []
    excluded_entries: dict[str, list[str]] = {}

    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(f"Rule[{idx}] is not an object")
            continue

        rule_id = rule.get("rule_id")
        detail_doc = rule.get("detail_doc")
        owned_paths = rule.get("owned_paths")
        excluded_paths = rule.get("excluded_paths", [])
        ownership_reason = rule.get("ownership_reason")
        reference_docs = rule.get("reference_docs", [])

        if not isinstance(rule_id, str) or not rule_id.strip():
            errors.append(f"Rule[{idx}] has invalid 'rule_id'")
            continue
        if rule_id in seen_rule_ids:
            errors.append(f"Duplicate rule_id: {rule_id}")
        seen_rule_ids.add(rule_id)

        if not isinstance(ownership_reason, str) or not ownership_reason.strip():
            errors.append(f"Rule[{rule_id}] has missing/empty 'ownership_reason'")

        if not isinstance(detail_doc, str) or not detail_doc.strip():
            errors.append(f"Rule[{rule_id}] has invalid 'detail_doc'")
        else:
            doc_path = _as_repo_path(repo_root, detail_doc)
            if not doc_path.exists():
                errors.append(f"Rule[{rule_id}] detail_doc not found: {detail_doc}")

        if reference_docs is None:
            reference_docs = []
        if not isinstance(reference_docs, list):
            errors.append(f"Rule[{rule_id}] has invalid 'reference_docs'")
            reference_docs = []
        for ref in reference_docs:
            if not isinstance(ref, str) or not ref.strip():
                errors.append(f"Rule[{rule_id}] contains invalid reference_doc entry")
                continue
            if not _as_repo_path(repo_root, ref).exists():
                errors.append(f"Rule[{rule_id}] reference_doc not found: {ref}")

        if not isinstance(owned_paths, list) or not owned_paths:
            errors.append(f"Rule[{rule_id}] has missing/empty 'owned_paths'")
            continue

        if excluded_paths is None:
            excluded_paths = []
        if not isinstance(excluded_paths, list):
            errors.append(f"Rule[{rule_id}] has invalid 'excluded_paths'")
            excluded_paths = []

        normalized_exclusions: list[str] = []
        for excluded in excluded_paths:
            if not isinstance(excluded, str) or not excluded.strip():
                errors.append(f"Rule[{rule_id}] contains invalid excluded path entry")
                continue
            normalized_excluded = normalize_repo_path(excluded)
            excluded_path = _as_repo_path(repo_root, normalized_excluded)
            if not excluded_path.exists():
                errors.append(f"Rule[{rule_id}] excluded path not found: {excluded}")
            if not any(
                isinstance(owned, str)
                and owned.strip()
                and owned_path_matches(normalized_excluded, normalize_repo_path(owned))
                for owned in owned_paths
            ):
                errors.append(
                    f"Rule[{rule_id}] excluded path is outside its owned paths: {excluded}"
                )
            normalized_exclusions.append(normalized_excluded)
        excluded_entries[rule_id] = normalized_exclusions

        for owned in owned_paths:
            if not isinstance(owned, str) or not owned.strip():
                errors.append(f"Rule[{rule_id}] contains invalid owned path entry")
                continue

            normalized_owned = normalize_repo_path(owned)
            owned_path = _as_repo_path(repo_root, normalized_owned)
            if not owned_path.exists():
                errors.append(f"Rule[{rule_id}] owned path not found: {owned}")

            prev_owner = path_owner.get(normalized_owned)
            if prev_owner and prev_owner != rule_id:
                errors.append(f"Owned path duplicated: {normalized_owned} (owners: {prev_owner}, {rule_id})")
            else:
                path_owner[normalized_owned] = rule_id
            owned_entries.append((normalized_owned, rule_id))

    for idx, (owned, owner) in enumerate(owned_entries):
        for other_owned, other_owner in owned_entries[idx + 1 :]:
            if owner == other_owner:
                continue
            if owned_path_matches(other_owned, owned):
                overlap_is_carved_out = any(
                    owned_path_matches(other_owned, excluded)
                    for excluded in excluded_entries.get(owner, [])
                )
            elif owned_path_matches(owned, other_owned):
                overlap_is_carved_out = any(
                    owned_path_matches(owned, excluded)
                    for excluded in excluded_entries.get(other_owner, [])
                )
            else:
                continue
            if not overlap_is_carved_out:
                errors.append(
                    f"Owned path overlap: {owned} ({owner}) <-> {other_owned} ({other_owner})"
                )

    parsed_rules = parse_ownership_rules(manifest)
    errors.extend(validate_excluded_path_replacement_owners(parsed_rules))
    errors.extend(validate_accountable_institution_join(repo_root, manifest))
    errors.extend(validate_owner_surface_statuses(manifest))
    errors.extend(validate_reference_institution_routes(manifest))
    errors.extend(validate_documentary_institution_projections(repo_root, manifest))
    if canonical_doc_source:
        errors.extend(validate_canonical_map_docs(repo_root, parsed_rules))

        for test_path in iter_verification_matrix_test_paths(canonical_doc_source):
            if not _as_repo_path(repo_root, test_path).exists():
                errors.append(f"Architecture verification test path not found: {test_path}")

    for surface in _REQUIRED_RATCHET_OWNER_SURFACES:
        if not _as_repo_path(repo_root, surface).exists():
            errors.append(f"Ratchet required surface not found: {surface}")
            continue
        matches = [rule.rule_id for rule in owners_for(surface, parsed_rules)]
        if not matches:
            errors.append(f"Ratchet required surface has no manifest owner: {surface}")
        elif len(matches) > 1:
            errors.append(
                f"Ratchet required surface has multiple manifest owners: {surface} (owners: {matches})"
            )

    if errors:
        print("Architecture docs contract: FAILED")
        for err in errors:
            print(f"- {err}")
        return 1

    print("Architecture docs contract: OK")
    print(f"- Rules: {len(rules)}")
    print(f"- Unique owned paths: {len(path_owner)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
