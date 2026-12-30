"""
Client requirements audit utility.

Purpose:
- Compare profile-reachable imports vs declared requirements files.
- Surface missing/undeclared dependencies in one run.
- Provide removal candidates (declared but not observed) as hints.
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata as importlib_metadata
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.platforms.client.build_profile import build_profile

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_NO_MODULE_RE = re.compile(r"No module named '([^']+)'")
_CANNOT_IMPORT_RE = re.compile(r"cannot import name '[^']+' from '([^']+)'")

# Common import-name -> distribution-name fallbacks.
_DIST_ALIAS: dict[str, str] = {
    "pil": "pillow",
    "email_validator": "email-validator",
    "email-validator": "email-validator",
    "genai": "google-genai",
    "google": "google-genai",
    "openai": "openai",
    "anthropic": "anthropic",
    "aiofiles": "aiofiles",
    "dashscope": "dashscope",
}

_INTERNAL_ROOTS = {"kait_os_main", "kait_sdk"}


@dataclass
class AuditResult:
    profile_name: str
    mode: str
    analyzed_modules: int
    third_party_import_roots: list[str]
    mapped_required_distributions: list[str]
    undeclared_but_used: list[str] = field(default_factory=list)
    runtime_declared_but_unused_candidates: list[str] = field(default_factory=list)
    runtime_declared_but_not_installed: list[str] = field(default_factory=list)
    preflight_missing_modules: list[str] = field(default_factory=list)
    preflight_missing_distributions: list[str] = field(default_factory=list)
    preflight_missing_not_declared: list[str] = field(default_factory=list)
    unresolved_import_roots: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _parse_requirements_file(path: Path) -> tuple[set[str], list[str]]:
    packages: set[str] = set()
    warnings: list[str] = []
    if not path.exists():
        warnings.append(f"requirements file missing: {path}")
        return packages, warnings

    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if line.startswith(("-r ", "--requirement ", "-e ", "--editable ")):
            warnings.append(f"{path}:{lineno} unsupported requirement directive: {line}")
            continue

        no_marker = line.split(";", 1)[0].strip()
        if "@" in no_marker:
            name = no_marker.split("@", 1)[0].strip()
            if name:
                packages.add(_normalize_dist_name(name))
            continue

        match = _REQ_NAME_RE.match(no_marker)
        if not match:
            warnings.append(f"{path}:{lineno} could not parse requirement: {line}")
            continue

        packages.add(_normalize_dist_name(match.group(1)))

    return packages, warnings


def _module_to_file(module_name: str, package_root: Path) -> Path | None:
    if not module_name.startswith("kait_os_main."):
        return None

    rel_parts = module_name.split(".")[1:]
    py_path = package_root.joinpath(*rel_parts).with_suffix(".py")
    if py_path.exists():
        return py_path

    init_path = package_root.joinpath(*rel_parts, "__init__.py")
    if init_path.exists():
        return init_path

    return None


def _is_third_party_root(root: str, stdlib_roots: set[str]) -> bool:
    if not root:
        return False
    if root in _INTERNAL_ROOTS:
        return False
    if root in stdlib_roots:
        return False
    return True


def _collect_third_party_import_roots(
    module_imports: list[str],
    package_root: Path,
) -> tuple[set[str], list[str]]:
    stdlib_roots = set(getattr(sys, "stdlib_module_names", set())) | set(sys.builtin_module_names)
    third_party_roots: set[str] = set()
    warnings: list[str] = []

    for module_name in module_imports:
        source_path = _module_to_file(module_name, package_root)
        if not source_path:
            continue
        try:
            source = source_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(source_path))
        except Exception as exc:
            warnings.append(f"failed to parse module {module_name} ({source_path}): {type(exc).__name__}: {exc}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if _is_third_party_root(root, stdlib_roots):
                        third_party_roots.add(root)
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    continue
                if not node.module:
                    continue
                root = node.module.split(".", 1)[0]
                if _is_third_party_root(root, stdlib_roots):
                    third_party_roots.add(root)

    return third_party_roots, warnings


def _build_import_to_dist_map() -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        mapping = importlib_metadata.packages_distributions()
    except Exception:
        mapping = {}

    for import_name, distributions in mapping.items():
        if not distributions:
            continue
        import_key = import_name.strip().lower()
        dist_name = _normalize_dist_name(distributions[0])
        result[import_key] = dist_name

    for import_name, dist_name in _DIST_ALIAS.items():
        result.setdefault(import_name.lower(), _normalize_dist_name(dist_name))

    return result


def _map_import_roots_to_distributions(
    import_roots: set[str],
    import_to_dist: dict[str, str],
) -> tuple[set[str], set[str]]:
    mapped: set[str] = set()
    unresolved: set[str] = set()
    for root in import_roots:
        key = root.lower()
        dist = import_to_dist.get(key)
        if dist:
            mapped.add(dist)
        else:
            unresolved.add(root)
    return mapped, unresolved


def _parse_preflight_missing_modules(preflight_report: Path) -> tuple[set[str], list[str]]:
    missing_modules: set[str] = set()
    warnings: list[str] = []
    if not preflight_report.exists():
        return missing_modules, warnings

    try:
        payload = json.loads(preflight_report.read_text(encoding="utf-8"))
    except Exception as exc:
        warnings.append(f"failed to parse preflight report {preflight_report}: {type(exc).__name__}: {exc}")
        return missing_modules, warnings

    failures = payload.get("module_import_failures")
    if not isinstance(failures, list):
        return missing_modules, warnings

    for failure in failures:
        if not isinstance(failure, dict):
            continue
        message = str(failure.get("message") or "")
        match = _NO_MODULE_RE.search(message)
        if match:
            missing_modules.add(match.group(1).split(".", 1)[0])
            continue
        match = _CANNOT_IMPORT_RE.search(message)
        if match:
            missing_modules.add(match.group(1).split(".", 1)[0])
            continue
        if "email-validator is not installed" in message:
            missing_modules.add("email_validator")

    return missing_modules, warnings


def _load_installed_distributions() -> set[str]:
    installed: set[str] = set()
    try:
        for dist in importlib_metadata.distributions():
            name = dist.metadata.get("Name") or dist.metadata.get("name") or dist.name
            if not name:
                continue
            installed.add(_normalize_dist_name(str(name)))
    except Exception:
        return installed
    return installed


def run_audit(
    *,
    project_root: Path,
    config_path: Path | None,
    mode: str,
    preflight_report: Path | None,
) -> AuditResult:
    profile = build_profile(project_root=project_root, config_path=config_path, mode_override=mode)
    package_root = project_root / "kait_os_main"

    runtime_requirements, runtime_warn = _parse_requirements_file(package_root / "requirements.txt")
    optional_requirements, optional_warn = _parse_requirements_file(package_root / "requirements-optional.txt")
    dev_requirements, dev_warn = _parse_requirements_file(package_root / "requirements-dev.txt")
    warnings = [*runtime_warn, *optional_warn, *dev_warn]

    third_party_roots, import_warn = _collect_third_party_import_roots(profile.module_imports, package_root)
    warnings.extend(import_warn)

    import_to_dist = _build_import_to_dist_map()
    mapped_used, unresolved_roots = _map_import_roots_to_distributions(third_party_roots, import_to_dist)

    declared_all = runtime_requirements | optional_requirements | dev_requirements
    undeclared_but_used = sorted(mapped_used - declared_all)
    runtime_declared_but_unused_candidates = sorted(runtime_requirements - mapped_used)

    installed_distributions = _load_installed_distributions()
    runtime_declared_but_not_installed = sorted(runtime_requirements - installed_distributions)

    preflight_missing_modules: set[str] = set()
    if preflight_report:
        missing_modules, preflight_warn = _parse_preflight_missing_modules(preflight_report)
        preflight_missing_modules = missing_modules
        warnings.extend(preflight_warn)

    preflight_missing_distributions, preflight_unresolved = _map_import_roots_to_distributions(
        preflight_missing_modules,
        import_to_dist,
    )
    unresolved_roots = unresolved_roots | preflight_unresolved

    preflight_missing_not_declared = sorted(preflight_missing_distributions - declared_all)

    return AuditResult(
        profile_name=str(profile.config.get("profile_name", "")),
        mode=str(profile.config.get("mode", "")),
        analyzed_modules=len(profile.module_imports),
        third_party_import_roots=sorted(third_party_roots),
        mapped_required_distributions=sorted(mapped_used),
        undeclared_but_used=undeclared_but_used,
        runtime_declared_but_unused_candidates=runtime_declared_but_unused_candidates,
        runtime_declared_but_not_installed=runtime_declared_but_not_installed,
        preflight_missing_modules=sorted(preflight_missing_modules),
        preflight_missing_distributions=sorted(preflight_missing_distributions),
        preflight_missing_not_declared=preflight_missing_not_declared,
        unresolved_import_roots=sorted(unresolved_roots),
        warnings=sorted(set(warnings)),
    )


def _print_summary(result: AuditResult) -> None:
    print("[Client Requirements Audit]")
    print(f"- profile: {result.profile_name} ({result.mode})")
    print(f"- analyzed_modules: {result.analyzed_modules}")
    print(f"- third_party_import_roots: {len(result.third_party_import_roots)}")
    print(f"- mapped_required_distributions: {len(result.mapped_required_distributions)}")
    print(f"- undeclared_but_used: {len(result.undeclared_but_used)}")
    print(f"- runtime_declared_but_not_installed: {len(result.runtime_declared_but_not_installed)}")
    print(f"- preflight_missing_distributions: {len(result.preflight_missing_distributions)}")
    print(f"- preflight_missing_not_declared: {len(result.preflight_missing_not_declared)}")
    print(f"- runtime_declared_but_unused_candidates: {len(result.runtime_declared_but_unused_candidates)}")
    print(f"- unresolved_import_roots: {len(result.unresolved_import_roots)}")
    print(f"- warnings: {len(result.warnings)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit KAIT client requirements coverage")
    parser.add_argument("--config", default=None, help="Profile config path (json)")
    parser.add_argument("--mode", choices=["balanced", "full"], default="balanced")
    parser.add_argument("--preflight-report", default="build/client_preflight_report.json")
    parser.add_argument("--report", default=None, help="Output report JSON path")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when critical gaps exist")
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parents[3]
    config_path = Path(args.config).resolve() if args.config else None
    preflight_report = Path(args.preflight_report).resolve() if args.preflight_report else None

    result = run_audit(
        project_root=project_root,
        config_path=config_path,
        mode=args.mode,
        preflight_report=preflight_report,
    )

    _print_summary(result)

    if args.report:
        report_path = Path(args.report).resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(result.to_payload(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"- report: {report_path}")

    if result.undeclared_but_used:
        print("- undeclared_but_used_items:")
        for item in result.undeclared_but_used:
            print(f"  - {item}")

    if result.preflight_missing_not_declared:
        print("- preflight_missing_not_declared_items:")
        for item in result.preflight_missing_not_declared:
            print(f"  - {item}")

    if result.runtime_declared_but_not_installed:
        print("- runtime_declared_but_not_installed_items:")
        for item in result.runtime_declared_but_not_installed[:40]:
            print(f"  - {item}")
        if len(result.runtime_declared_but_not_installed) > 40:
            print(f"  - ... and {len(result.runtime_declared_but_not_installed) - 40} more")

    if args.strict:
        has_critical = bool(result.undeclared_but_used or result.preflight_missing_not_declared)
        if has_critical:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
