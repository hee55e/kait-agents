from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence
from uuid import UUID

SUPPORTED_CODE_PATH_PREFIXES = (
    ".github/",
    ".gitignore",
    "AGENTS.md",
    "README.md",
    "CONTRIBUTING.md",
    "pytest.ini",
    "structure_generator.py",
    "kait_os_main/",
    "kait_studio/",
    "kait_desktop/",
    "kait_core/",
    "kait_core_desktop/",
    "scripts/",
    "deploy/",
    "workbench/",
    "kait_plugins/",
    "plugins/",
    "Start-KAIT",
    "Stop-KAIT",
    "Restart-KAIT",
)

# These trees contain review inputs, design notes, and generated deliverables.
# They may live beside Studio source, but they are not active runtime/code-owner
# surfaces and must not be routed to a fallback architecture owner.
NON_RUNTIME_REVIEW_PATH_PREFIXES = (
    "kait_studio/aletheia_review/",
    "kait_studio/artifacts/",
    "kait_studio/deliverables/",
    "kait_studio/docs/",
    "kait_studio/docx-review/",
    "kait_studio/world_review/",
)

CANONICAL_MAP_DOCS = (
    "KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE.md",
    "KAIT DOCS/KAIT_OS_MAIN_SYSTEM_ARCHITECTURE_DIAGRAM.md",
    "KAIT DOCS/KAIT_OS_MAIN_SEQUENCE_DIAGRAM.md",
    "KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE_REFERENCE.md",
)

_CHANGED_PATH_RE = re.compile(r"^(?:[ MARCUD?!]{1,2}\s+)?(.+?)\s*$")


@dataclass(frozen=True)
class OwnershipRule:
    rule_id: str
    detail_doc: str
    reference_docs: tuple[str, ...]
    owned_paths: tuple[str, ...]
    excluded_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class OwnerImpact:
    changed_path: str
    owner_rule_ids: tuple[str, ...]
    required_docs: tuple[str, ...]


@dataclass(frozen=True)
class AccountableInstitutionBinding:
    institution_id: str
    scope_type: str
    scope_id: str
    actor_type: str
    ai_instance_id: str
    required_runtime_state: str


@dataclass(frozen=True)
class AccountableInstitutionJoin:
    schema_version: int
    authority_effect: str
    account_scope: str
    bindings: tuple[AccountableInstitutionBinding, ...]


_INSTITUTION_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_JOIN_ALLOWED_KEYS = frozenset({"schema_version", "authority_effect", "account_scope", "bindings"})
_BINDING_ALLOWED_KEYS = frozenset(
    {
        "institution_id",
        "scope_type",
        "scope_id",
        "actor_type",
        "ai_instance_id",
        "required_runtime_state",
    }
)
_PERMISSION_INFERENCE_KEYS = frozenset(
    {
        "permissions",
        "capabilities",
        "allowed_tools",
        "denied_tools",
        "role",
        "role_spec",
        "grants",
        "delegation",
        "reports_to",
        "can_execute",
    }
)

_OWNER_SURFACE_STATUSES = frozenset(
    {
        "implementation_current",
        "mixed_current",
        "document_contract_current",
        "target_contract",
        "proposal_only",
    }
)
_REFERENCE_ROUTE_ALLOWED_KEYS = frozenset(
    {"route_id", "scope_type", "scope_id", "actor_type", "ai_instance_id"}
)
_REFERENCE_ROUTE_SECTION_KEYS = frozenset({"schema_version", "authority_effect", "routes"})
_PROJECTION_ALLOWED_KEYS = frozenset(
    {"institution_id", "scope_id", "document_path", "projection_kind"}
)
_PROJECTION_SECTION_KEYS = frozenset({"schema_version", "authority_effect", "entries"})
_PROFILE_AUTHORITY_FIELDS = frozenset(
    {
        "name",
        "display_name",
        "title",
        "category",
        "purpose",
        "profile_status",
        "tools",
        "allowed_tools",
        "denied_tools",
        "capabilities",
        "permissions",
        "credentials",
        "workspace",
        "folder",
        "role",
        "role_spec",
        "grants",
        "reports_to",
        "can_execute",
    }
)
_REFERENCE_ROUTE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


def load_manifest(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError(f"Manifest not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON manifest: {path} ({exc})") from exc


def parse_accountable_institution_join(manifest: dict) -> AccountableInstitutionJoin | None:
    raw_join = manifest.get("accountable_institution_join")
    if raw_join is None:
        return None
    if not isinstance(raw_join, dict):
        raise ValueError("accountable_institution_join must be an object")

    raw_bindings = raw_join.get("bindings")
    if not isinstance(raw_bindings, list):
        raise ValueError("accountable_institution_join.bindings must be a list")

    bindings: list[AccountableInstitutionBinding] = []
    for raw_binding in raw_bindings:
        if not isinstance(raw_binding, dict):
            raise ValueError("accountable_institution_join binding must be an object")
        bindings.append(
            AccountableInstitutionBinding(
                institution_id=str(raw_binding.get("institution_id") or "").strip(),
                scope_type=str(raw_binding.get("scope_type") or "ownership_rule").strip(),
                scope_id=str(raw_binding.get("scope_id") or "").strip(),
                actor_type=str(raw_binding.get("actor_type") or "ai_instance").strip(),
                ai_instance_id=str(raw_binding.get("ai_instance_id") or "").strip(),
                required_runtime_state=str(raw_binding.get("required_runtime_state") or "on").strip(),
            )
        )

    return AccountableInstitutionJoin(
        schema_version=raw_join.get("schema_version"),
        authority_effect=str(raw_join.get("authority_effect") or "none").strip(),
        account_scope=str(raw_join.get("account_scope") or "single_owner").strip(),
        bindings=tuple(bindings),
    )


def validate_accountable_institution_join(repo_root: Path, manifest: dict) -> list[str]:
    raw_join = manifest.get("accountable_institution_join")
    if raw_join is None:
        return []

    errors: list[str] = []
    if not isinstance(raw_join, dict):
        return ["manifest.join_invalid: accountable_institution_join must be an object"]

    unknown_join_keys = sorted(set(raw_join) - _JOIN_ALLOWED_KEYS)
    for key in unknown_join_keys:
        code = (
            "manifest.permission_inference_forbidden"
            if key in _PERMISSION_INFERENCE_KEYS
            else "manifest.join_invalid"
        )
        errors.append(f"{code}: accountable_institution_join contains forbidden field {key!r}")

    if raw_join.get("schema_version") != 1:
        errors.append("manifest.join_invalid: accountable_institution_join.schema_version must equal 1")
    if raw_join.get("authority_effect", "none") != "none":
        errors.append(
            "manifest.permission_inference_forbidden: accountable_institution_join.authority_effect must be 'none'"
        )
    if raw_join.get("account_scope", "single_owner") != "single_owner":
        errors.append("manifest.join_invalid: accountable_institution_join.account_scope must be 'single_owner'")

    raw_bindings = raw_join.get("bindings")
    if not isinstance(raw_bindings, list) or not raw_bindings:
        errors.append("manifest.join_invalid: accountable_institution_join.bindings must be a non-empty list")
        return errors

    rules_by_id = {
        str(rule.get("rule_id") or "").strip(): rule
        for rule in manifest.get("ownership_rules", [])
        if isinstance(rule, dict) and str(rule.get("rule_id") or "").strip()
    }
    seen_institutions: set[str] = set()
    seen_scopes: set[tuple[str, str]] = set()

    for index, raw_binding in enumerate(raw_bindings):
        prefix = f"accountable_institution_join.bindings[{index}]"
        if not isinstance(raw_binding, dict):
            errors.append(f"manifest.join_invalid: {prefix} must be an object")
            continue

        unknown_binding_keys = sorted(set(raw_binding) - _BINDING_ALLOWED_KEYS)
        for key in unknown_binding_keys:
            code = (
                "manifest.permission_inference_forbidden"
                if key in _PERMISSION_INFERENCE_KEYS
                else "manifest.join_invalid"
            )
            errors.append(f"{code}: {prefix} contains forbidden field {key!r}")

        institution_id = str(raw_binding.get("institution_id") or "").strip()
        if not _INSTITUTION_ID_RE.fullmatch(institution_id):
            errors.append(f"manifest.join_invalid: {prefix}.institution_id is invalid")
        elif institution_id in seen_institutions:
            errors.append(f"manifest.duplicate_institution: duplicate institution_id {institution_id!r}")
        else:
            seen_institutions.add(institution_id)

        scope_type = str(raw_binding.get("scope_type") or "ownership_rule").strip()
        scope_id = str(raw_binding.get("scope_id") or "").strip()
        if scope_type != "ownership_rule":
            errors.append(f"manifest.join_invalid: {prefix}.scope_type must be 'ownership_rule'")
        scope_key = (scope_type, scope_id)
        if scope_key in seen_scopes:
            errors.append(f"manifest.duplicate_scope: duplicate accountable scope {scope_id!r}")
        else:
            seen_scopes.add(scope_key)

        rule = rules_by_id.get(scope_id)
        if rule is None:
            errors.append(f"manifest.scope_rule_missing: accountable scope rule not found: {scope_id}")
        else:
            detail_doc = str(rule.get("detail_doc") or "").strip()
            if not detail_doc or not (repo_root / detail_doc).exists():
                errors.append(
                    f"manifest.scope_detail_doc_missing: accountable scope detail_doc not found: {scope_id}::{detail_doc}"
                )
            if not str(rule.get("ownership_reason") or "").strip():
                errors.append(f"manifest.join_invalid: accountable scope has no ownership_reason: {scope_id}")

        if str(raw_binding.get("actor_type") or "ai_instance").strip() != "ai_instance":
            errors.append(f"manifest.join_invalid: {prefix}.actor_type must be 'ai_instance'")

        ai_instance_id = str(raw_binding.get("ai_instance_id") or "").strip()
        try:
            normalized_ai_instance_id = str(UUID(ai_instance_id))
        except (ValueError, AttributeError):
            normalized_ai_instance_id = None
        if normalized_ai_instance_id is None or normalized_ai_instance_id != ai_instance_id:
            errors.append(f"manifest.join_invalid: {prefix}.ai_instance_id must be a lowercase canonical UUID")

        if str(raw_binding.get("required_runtime_state") or "on").strip() != "on":
            errors.append(f"manifest.join_invalid: {prefix}.required_runtime_state must be 'on'")

    return errors


def _canonical_uuid(value: object) -> str | None:
    raw = str(value or "").strip()
    try:
        normalized = str(UUID(raw))
    except (ValueError, AttributeError):
        return None
    return normalized if normalized == raw else None


def _is_documentary_owner_path(raw: str) -> bool:
    path = normalize_repo_path(raw)
    suffix = Path(path).suffix.lower()
    return path.startswith("KAIT DOCS/") or suffix in {".md", ".markdown"}


def validate_owner_surface_statuses(manifest: dict) -> list[str]:
    errors: list[str] = []
    for index, rule in enumerate(manifest.get("ownership_rules", [])):
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("rule_id") or f"index:{index}").strip()
        status = rule.get("owner_surface_status")
        if status is None:
            errors.append(
                f"manifest.owner_surface_status_missing: Rule[{rule_id}] has no owner_surface_status"
            )
            continue
        if status not in _OWNER_SURFACE_STATUSES:
            errors.append(
                f"manifest.owner_surface_status_invalid: Rule[{rule_id}] has invalid owner_surface_status {status!r}"
            )
            continue

        owned_paths = [
            normalize_repo_path(str(path))
            for path in rule.get("owned_paths", []) or []
            if str(path).strip()
        ]
        documentary_paths = [path for path in owned_paths if _is_documentary_owner_path(path)]
        implementation_paths = [path for path in owned_paths if not _is_documentary_owner_path(path)]

        if status == "implementation_current" and not implementation_paths:
            errors.append(
                f"manifest.owner_surface_status_shape: Rule[{rule_id}] implementation_current requires an implementation path"
            )
        elif status == "mixed_current" and (not documentary_paths or not implementation_paths):
            errors.append(
                f"manifest.owner_surface_status_shape: Rule[{rule_id}] mixed_current requires documentary and implementation paths"
            )
        elif status in {"document_contract_current", "target_contract", "proposal_only"} and implementation_paths:
            errors.append(
                f"manifest.owner_surface_status_shape: Rule[{rule_id}] {status} cannot own implementation paths: {implementation_paths}"
            )
    return errors


def validate_reference_institution_routes(manifest: dict) -> list[str]:
    section = manifest.get("reference_institution_routes")
    if section is None:
        return []
    if not isinstance(section, dict):
        return ["manifest.reference_route_invalid: reference_institution_routes must be an object"]

    errors: list[str] = []
    for key in sorted(set(section) - _REFERENCE_ROUTE_SECTION_KEYS):
        code = (
            "manifest.reference_route_authority_forbidden"
            if key in _PROFILE_AUTHORITY_FIELDS or key in _PERMISSION_INFERENCE_KEYS
            else "manifest.reference_route_invalid"
        )
        errors.append(f"{code}: reference_institution_routes contains forbidden field {key!r}")
    if section.get("schema_version") != 1:
        errors.append("manifest.reference_route_invalid: schema_version must equal 1")
    if section.get("authority_effect", "none") != "none":
        errors.append(
            "manifest.reference_route_authority_forbidden: authority_effect must equal 'none'"
        )

    routes = section.get("routes")
    if not isinstance(routes, list) or not routes:
        errors.append("manifest.reference_route_invalid: routes must be a non-empty list")
        return errors

    rules_by_id = {
        str(rule.get("rule_id") or "").strip(): rule
        for rule in manifest.get("ownership_rules", [])
        if isinstance(rule, dict) and str(rule.get("rule_id") or "").strip()
    }
    accountable_ids = {
        str(binding.get("ai_instance_id") or "").strip()
        for binding in (manifest.get("accountable_institution_join") or {}).get("bindings", [])
        if isinstance(binding, dict)
    }
    seen_route_ids: set[str] = set()
    seen_actor_ids: set[str] = set()

    for index, route in enumerate(routes):
        prefix = f"reference_institution_routes.routes[{index}]"
        if not isinstance(route, dict):
            errors.append(f"manifest.reference_route_invalid: {prefix} must be an object")
            continue
        for key in sorted(set(route) - _REFERENCE_ROUTE_ALLOWED_KEYS):
            code = (
                "manifest.reference_route_authority_forbidden"
                if key in _PROFILE_AUTHORITY_FIELDS or key in _PERMISSION_INFERENCE_KEYS
                else "manifest.reference_route_invalid"
            )
            errors.append(f"{code}: {prefix} contains forbidden field {key!r}")

        route_id = str(route.get("route_id") or "").strip()
        if not _REFERENCE_ROUTE_ID_RE.fullmatch(route_id):
            errors.append(f"manifest.reference_route_invalid: {prefix}.route_id is invalid")
        elif route_id in seen_route_ids:
            errors.append(f"manifest.reference_route_duplicate: duplicate route_id {route_id!r}")
        else:
            seen_route_ids.add(route_id)

        if str(route.get("scope_type") or "ownership_rule").strip() != "ownership_rule":
            errors.append(f"manifest.reference_route_invalid: {prefix}.scope_type must be 'ownership_rule'")
        scope_id = str(route.get("scope_id") or "").strip()
        if scope_id not in rules_by_id:
            errors.append(
                f"manifest.reference_route_scope_missing: reference route scope rule not found: {scope_id}"
            )
        if str(route.get("actor_type") or "ai_instance").strip() != "ai_instance":
            errors.append(f"manifest.reference_route_invalid: {prefix}.actor_type must be 'ai_instance'")

        ai_instance_id = _canonical_uuid(route.get("ai_instance_id"))
        if ai_instance_id is None:
            errors.append(
                f"manifest.reference_route_invalid: {prefix}.ai_instance_id must be a lowercase canonical UUID"
            )
        elif ai_instance_id in seen_actor_ids:
            errors.append(
                f"manifest.reference_route_duplicate: duplicate reference actor UUID {ai_instance_id!r}"
            )
        else:
            seen_actor_ids.add(ai_instance_id)
        if ai_instance_id in accountable_ids:
            errors.append(
                f"manifest.reference_route_accountable_overlap: reference actor is already accountable: {ai_instance_id}"
            )
    return errors


def validate_documentary_institution_projections(repo_root: Path, manifest: dict) -> list[str]:
    section = manifest.get("documentary_institution_projections")
    if section is None:
        return []
    if not isinstance(section, dict):
        return [
            "manifest.projection_invalid: documentary_institution_projections must be an object"
        ]

    errors: list[str] = []
    for key in sorted(set(section) - _PROJECTION_SECTION_KEYS):
        code = (
            "manifest.projection_profile_field_forbidden"
            if key in _PROFILE_AUTHORITY_FIELDS or key in _PERMISSION_INFERENCE_KEYS
            else "manifest.projection_invalid"
        )
        errors.append(f"{code}: documentary_institution_projections contains forbidden field {key!r}")
    if section.get("schema_version") != 1:
        errors.append("manifest.projection_invalid: schema_version must equal 1")
    if section.get("authority_effect", "none") != "none":
        errors.append("manifest.projection_profile_field_forbidden: authority_effect must equal 'none'")

    entries = section.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append("manifest.projection_invalid: entries must be a non-empty list")
        return errors

    joined_scopes = {
        str(binding.get("institution_id") or "").strip(): str(binding.get("scope_id") or "").strip()
        for binding in (manifest.get("accountable_institution_join") or {}).get("bindings", [])
        if isinstance(binding, dict)
    }
    rules_by_id = {
        str(rule.get("rule_id") or "").strip(): rule
        for rule in manifest.get("ownership_rules", [])
        if isinstance(rule, dict) and str(rule.get("rule_id") or "").strip()
    }
    seen: set[tuple[str, str, str]] = set()

    for index, entry in enumerate(entries):
        prefix = f"documentary_institution_projections.entries[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"manifest.projection_invalid: {prefix} must be an object")
            continue
        for key in sorted(set(entry) - _PROJECTION_ALLOWED_KEYS):
            code = (
                "manifest.projection_profile_field_forbidden"
                if key in _PROFILE_AUTHORITY_FIELDS or key in _PERMISSION_INFERENCE_KEYS
                else "manifest.projection_invalid"
            )
            errors.append(f"{code}: {prefix} contains forbidden field {key!r}")

        institution_id = str(entry.get("institution_id") or "").strip()
        scope_id = str(entry.get("scope_id") or "").strip()
        document_path = normalize_repo_path(str(entry.get("document_path") or ""))
        projection_kind = str(entry.get("projection_kind") or "").strip()

        joined_scope = joined_scopes.get(institution_id)
        if joined_scope is None:
            errors.append(
                f"manifest.projection_institution_missing: accountable institution not found: {institution_id}"
            )
        elif joined_scope != scope_id:
            errors.append(
                f"manifest.projection_scope_mismatch: {institution_id} is joined to {joined_scope}, not {scope_id}"
            )
        if projection_kind != "secondary_accountability_reference":
            errors.append(
                f"manifest.projection_invalid: {prefix}.projection_kind must be 'secondary_accountability_reference'"
            )
        if not document_path or not (repo_root / document_path).exists():
            errors.append(f"manifest.projection_document_missing: document not found: {document_path}")

        rule = rules_by_id.get(scope_id)
        admitted_docs: set[str] = set()
        if rule is not None:
            admitted_docs.add(normalize_repo_path(str(rule.get("detail_doc") or "")))
            admitted_docs.update(
                normalize_repo_path(str(path))
                for path in rule.get("reference_docs", []) or []
                if str(path).strip()
            )
            admitted_docs.update(
                normalize_repo_path(str(path))
                for path in rule.get("owned_paths", []) or []
                if _is_documentary_owner_path(str(path))
            )
        if rule is not None and document_path not in admitted_docs:
            errors.append(
                f"manifest.projection_document_unadmitted: {document_path} is not admitted by Rule[{scope_id}]"
            )

        identity = (institution_id, document_path, projection_kind)
        if identity in seen:
            errors.append(f"manifest.projection_duplicate: duplicate projection {identity}")
        else:
            seen.add(identity)
    return errors


def normalize_repo_path(raw: str) -> str:
    path = raw.strip().strip('"').replace("\\", "/").rstrip(".,)")
    while path.endswith("/"):
        path = path[:-1]
    return path


def is_pattern_or_placeholder_path(raw: str) -> bool:
    return any(marker in raw for marker in ("{", "}", "*", "?"))


def is_supported_repo_path(raw: str) -> bool:
    return raw.startswith(SUPPORTED_CODE_PATH_PREFIXES)


def is_architecture_owner_candidate(raw: str) -> bool:
    """Return whether a changed path requires an active architecture owner."""
    normalized = normalize_repo_path(raw)
    return is_supported_repo_path(normalized) and not normalized.startswith(
        NON_RUNTIME_REVIEW_PATH_PREFIXES
    )


def is_test_path(raw: str) -> bool:
    return (
        raw.startswith("kait_os_main/tests/")
        or "/tests/" in raw
        or ".test." in raw
        or raw.endswith(".test.ts")
        or raw.endswith(".test.tsx")
    )


def iter_documented_code_paths(text: str) -> list[str]:
    paths: list[str] = []
    for match in re.finditer(r"`([^`]+)`", text):
        raw = normalize_repo_path(match.group(1))
        if not raw or not is_supported_repo_path(raw):
            continue
        if is_pattern_or_placeholder_path(raw):
            continue
        paths.append(raw)
    return sorted(set(paths))


def iter_verification_matrix_test_paths(text: str) -> list[str]:
    marker = "## 16. Architecture Contract Verification Matrix"
    if marker not in text:
        return []
    section = text.split(marker, 1)[1]
    paths: list[str] = []
    for match in re.finditer(r"`([^`]*(?:test_[^`]*|[^`]*\.test\.[^`]*)[^`]*)`", section):
        raw = normalize_repo_path(match.group(1))
        if not raw or is_pattern_or_placeholder_path(raw):
            continue
        if is_supported_repo_path(raw):
            paths.append(raw)
    return sorted(set(paths))


def owned_path_matches(code_path: str, owned_path: str) -> bool:
    code_path = normalize_repo_path(code_path)
    owned_path = normalize_repo_path(owned_path)
    return code_path == owned_path or code_path.startswith(f"{owned_path}/")


def parse_ownership_rules(manifest: dict) -> tuple[OwnershipRule, ...]:
    parsed: list[OwnershipRule] = []
    for rule in manifest.get("ownership_rules", []):
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("rule_id") or "").strip()
        detail_doc = normalize_repo_path(str(rule.get("detail_doc") or ""))
        reference_docs = tuple(
            normalize_repo_path(str(item))
            for item in rule.get("reference_docs", []) or []
            if str(item).strip()
        )
        owned_paths = tuple(
            normalize_repo_path(str(item))
            for item in rule.get("owned_paths", []) or []
            if str(item).strip()
        )
        excluded_paths = tuple(
            normalize_repo_path(str(item))
            for item in rule.get("excluded_paths", []) or []
            if str(item).strip()
        )
        if rule_id:
            parsed.append(
                OwnershipRule(
                    rule_id=rule_id,
                    detail_doc=detail_doc,
                    reference_docs=reference_docs,
                    owned_paths=owned_paths,
                    excluded_paths=excluded_paths,
                )
            )
    return tuple(parsed)


def owners_for(code_path: str, rules: Sequence[OwnershipRule]) -> tuple[OwnershipRule, ...]:
    matches = [
        rule
        for rule in rules
        if any(owned_path_matches(code_path, owned) for owned in rule.owned_paths)
        and not any(owned_path_matches(code_path, excluded) for excluded in rule.excluded_paths)
    ]
    return tuple(sorted(matches, key=lambda rule: rule.rule_id))


def validate_excluded_path_replacement_owners(
    rules: Sequence[OwnershipRule],
) -> list[str]:
    """Require every ownership carve-out to resolve to one other effective owner."""
    errors: list[str] = []
    for excluding_rule in rules:
        for excluded_path in excluding_rule.excluded_paths:
            replacement_owner_ids = [
                owner.rule_id
                for owner in owners_for(excluded_path, rules)
                if owner.rule_id != excluding_rule.rule_id
            ]
            if len(replacement_owner_ids) != 1:
                errors.append(
                    f"Rule[{excluding_rule.rule_id}] excluded path must resolve to exactly one "
                    f"replacement owner: {excluded_path} (owners: {replacement_owner_ids})"
                )
    return errors


def parse_changed_paths(lines: Iterable[str]) -> tuple[str, ...]:
    paths: list[str] = []
    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        if " -> " in line:
            source, destination = line.split(" -> ", 1)
            source_match = _CHANGED_PATH_RE.match(source)
            if source_match:
                source_path = normalize_repo_path(source_match.group(1))
                if source_path:
                    paths.append(source_path)
            line = destination
        match = _CHANGED_PATH_RE.match(line)
        if not match:
            continue
        path = normalize_repo_path(match.group(1))
        if path:
            paths.append(path)
    return tuple(sorted(set(paths)))


def owner_impacts_for_paths(
    changed_paths: Iterable[str],
    rules: Sequence[OwnershipRule],
) -> tuple[OwnerImpact, ...]:
    impacts: list[OwnerImpact] = []
    for changed_path in sorted({normalize_repo_path(path) for path in changed_paths if path.strip()}):
        matched_rules = owners_for(changed_path, rules)
        required_docs = tuple(
            sorted(
                {
                    doc
                    for rule in matched_rules
                    for doc in (rule.detail_doc, *rule.reference_docs)
                    if doc
                }
            )
        )
        impacts.append(
            OwnerImpact(
                changed_path=changed_path,
                owner_rule_ids=tuple(rule.rule_id for rule in matched_rules),
                required_docs=required_docs,
            )
        )
    return tuple(impacts)


def validate_canonical_map_docs(
    repo_root: Path,
    rules: Sequence[OwnershipRule],
    *,
    map_docs: Sequence[str] = CANONICAL_MAP_DOCS,
) -> list[str]:
    errors: list[str] = []
    for doc_rel in map_docs:
        doc_path = repo_root / doc_rel
        if not doc_path.exists():
            errors.append(f"Canonical map doc not found: {doc_rel}")
            continue
        source = doc_path.read_text(encoding="utf-8")
        for code_path in iter_documented_code_paths(source):
            if is_test_path(code_path):
                continue
            if not (repo_root / code_path).exists():
                errors.append(f"Canonical map path not found: {doc_rel}::{code_path}")
                continue
            matches = owners_for(code_path, rules)
            if not matches:
                errors.append(f"Canonical map path has no manifest owner: {doc_rel}::{code_path}")
            elif len(matches) > 1:
                errors.append(
                    "Canonical map path has multiple manifest owners: "
                    f"{doc_rel}::{code_path} (owners: {[rule.rule_id for rule in matches]})"
                )
    return errors
