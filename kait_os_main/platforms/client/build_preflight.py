"""
Client build preflight gate.

Goals:
- Validate all modules from build profile are importable.
- Validate manifest-defined registry entries are actually loaded.
- Fail fast before packaging when mismatches are detected.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.platforms.client.build_profile import (
    BuildFilter,
    BuildProfileResult,
    _collect_runtime_port_modules,
    build_profile,
)
from kait_os_main.utils.subprocess_text import run_subprocess_text


@dataclass
class PreflightIssue:
    code: str
    target: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class PreflightResult:
    ok: bool
    profile_name: str
    mode: str
    checked_modules: int
    module_import_failures: list[PreflightIssue] = field(default_factory=list)
    registry_failures: list[PreflightIssue] = field(default_factory=list)
    warnings: list[PreflightIssue] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "profile_name": self.profile_name,
            "mode": self.mode,
            "checked_modules": self.checked_modules,
            "module_import_failures": [asdict(item) for item in self.module_import_failures],
            "registry_failures": [asdict(item) for item in self.registry_failures],
            "warnings": [asdict(item) for item in self.warnings],
        }

    @property
    def error_count(self) -> int:
        return len(self.module_import_failures) + len(self.registry_failures)


def _build_filter(project_root: Path, profile: BuildProfileResult) -> BuildFilter:
    config = profile.config or {}
    return BuildFilter(
        project_root,
        use_gitignore=bool(config.get("use_gitignore")),
        exclude_dirs=config.get("exclude_dirs", []),
        exclude_globs=config.get("exclude_globs", []),
        force_include_globs=config.get("force_include_globs", []),
    )


def _load_manifest(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"{path}: {type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return None, f"{path}: manifest is not an object"
    return data, None


def _parse_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item]
    if isinstance(value, str) and value:
        return [value]
    return []


def _collect_handler_expectations(
    package_root: Path,
    build_filter: BuildFilter,
) -> tuple[set[str], set[str], list[str]]:
    expected_handler_names: set[str] = set()
    expected_provider_types: set[str] = set()
    errors: list[str] = []

    manifests_root = package_root / "tools" / "handlers"
    for manifest_path in manifests_root.rglob("manifest.json"):
        if build_filter.should_ignore(manifest_path):
            continue
        manifest, error = _load_manifest(manifest_path)
        if error:
            errors.append(error)
            continue
        assert manifest is not None

        handler_name = manifest.get("handler_name")
        if isinstance(handler_name, str) and handler_name:
            expected_handler_names.add(handler_name)

        expected_provider_types.update(_parse_string_list(manifest.get("provider_types")))

        additional = manifest.get("additional_handlers")
        if isinstance(additional, list):
            for item in additional:
                if not isinstance(item, dict):
                    continue
                additional_handler_name = str(item.get("handler_name") or item.get("class_name") or "").strip()
                if additional_handler_name:
                    expected_handler_names.add(additional_handler_name)
                expected_provider_types.update(_parse_string_list(item.get("provider_types")))

    return expected_handler_names, expected_provider_types, errors


def _collect_manifest_values(
    root: Path,
    key: str,
    build_filter: BuildFilter,
    pattern: str = "**/manifest.json",
) -> tuple[set[str], list[str]]:
    values: set[str] = set()
    errors: list[str] = []
    for manifest_path in root.glob(pattern):
        if build_filter.should_ignore(manifest_path):
            continue
        manifest, error = _load_manifest(manifest_path)
        if error:
            errors.append(error)
            continue
        assert manifest is not None
        raw = manifest.get(key)
        if isinstance(raw, str) and raw:
            values.add(raw)
    return values, errors


def _extend_registry_mismatch_failures(
    *,
    failures: list[PreflightIssue],
    target: str,
    expected: set[str],
    loaded: set[str],
    missing_label: str,
    unexpected_label: str,
) -> None:
    missing = sorted(expected - loaded)
    unexpected = sorted(loaded - expected)

    if missing:
        failures.append(
            PreflightIssue(
                code="REGISTRY_MISSING_TYPES",
                target=target,
                message=f"Missing {missing_label}: {', '.join(missing[:30])}",
                details={
                    "expected_count": len(expected),
                    "loaded_count": len(loaded),
                    "missing_count": len(missing),
                    "missing_examples": missing[:30],
                },
            )
        )

    if unexpected:
        failures.append(
            PreflightIssue(
                code="REGISTRY_UNEXPECTED_TYPES",
                target=target,
                message=f"Unexpected {unexpected_label}: {', '.join(unexpected[:30])}",
                details={
                    "expected_count": len(expected),
                    "loaded_count": len(loaded),
                    "unexpected_count": len(unexpected),
                    "unexpected_examples": unexpected[:30],
                },
            )
        )

    if missing or unexpected:
        failures.append(
            PreflightIssue(
                code="REGISTRY_COUNT_MISMATCH",
                target=target,
                message=(
                    "Registry count mismatch "
                    f"(expected={len(expected)}, loaded={len(loaded)}, "
                    f"missing={len(missing)}, unexpected={len(unexpected)})"
                ),
                details={
                    "expected_count": len(expected),
                    "loaded_count": len(loaded),
                    "missing_count": len(missing),
                    "unexpected_count": len(unexpected),
                    "missing_examples": missing[:30],
                    "unexpected_examples": unexpected[:30],
                },
            )
        )


_BATCH_IMPORT_SCRIPT = r"""
import importlib
import json
import sys
from pathlib import Path

input_path = Path(sys.argv[1])
max_failures = int(sys.argv[2])
payload = json.loads(input_path.read_text(encoding="utf-8"))
modules = payload.get("modules") or []

failures = []
checked = 0
stopped = False

for module_name in modules:
    checked += 1
    try:
        importlib.import_module(module_name)
    except Exception as exc:
        failures.append({
            "module": module_name,
            "error": f"{type(exc).__name__}: {exc}",
        })
        if len(failures) >= max_failures:
            stopped = True
            break

print(json.dumps({
    "checked": checked,
    "failures": failures,
    "stopped": stopped,
}, ensure_ascii=False))
"""


def _verify_profile_module_imports(
    profile: BuildProfileResult,
    *,
    project_root: Path,
    max_failures: int = 50,
    timeout_seconds: int = 600,
) -> tuple[list[PreflightIssue], list[PreflightIssue]]:
    errors: list[PreflightIssue] = []
    warnings: list[PreflightIssue] = []
    payload = {"modules": list(profile.module_imports)}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        tmp_path = Path(tmp.name)
        json.dump(payload, tmp, ensure_ascii=False)

    cmd = [
        sys.executable,
        "-c",
        _BATCH_IMPORT_SCRIPT,
        str(tmp_path),
        str(max_failures),
    ]

    preflight_env = os.environ.copy()
    preflight_env.setdefault("KAIT_DISABLE_STARTUP_PREFETCH", "true")

    try:
        completed = run_subprocess_text(
            cmd,
            capture_output=True,
            check=False,
            cwd=str(project_root),
            timeout=timeout_seconds,
            env=preflight_env,
        )
    except subprocess.TimeoutExpired as exc:
        errors.append(
            PreflightIssue(
                code="MODULE_IMPORT_TIMEOUT",
                target="module_imports",
                message=f"Module import batch timed out after {timeout_seconds}s: {exc}",
            )
        )
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        return errors, warnings

    try:
        tmp_path.unlink(missing_ok=True)
    except Exception:
        pass

    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()
        errors.append(
            PreflightIssue(
                code="MODULE_IMPORT_BATCH_FAILED",
                target="module_imports",
                message=details or f"batch importer exited with {completed.returncode}",
            )
        )
        return errors, warnings

    raw = (completed.stdout or "").strip()
    try:
        result = json.loads(raw) if raw else {}
    except Exception as exc:
        errors.append(
            PreflightIssue(
                code="MODULE_IMPORT_BATCH_PARSE_FAILED",
                target="module_imports",
                message=f"{type(exc).__name__}: {exc}",
                details={"stdout": raw[:4000], "stderr": (completed.stderr or "")[:4000]},
            )
        )
        return errors, warnings

    failures = result.get("failures") if isinstance(result, dict) else []
    if isinstance(failures, list):
        for failure in failures:
            if not isinstance(failure, dict):
                continue
            target = str(failure.get("module") or "unknown_module")
            message = str(failure.get("error") or "import failed")
            errors.append(
                PreflightIssue(
                    code="MODULE_IMPORT_FAILED",
                    target=target,
                    message=message,
                )
            )

    if bool(result.get("stopped")):
        warnings.append(
            PreflightIssue(
                code="MODULE_IMPORT_CHECK_STOPPED",
                target="module_imports",
                message=f"Stopped after {max_failures} failures.",
            )
        )

    return errors, warnings


def _check_registry_manifest_alignment(
    package_root: Path,
    build_filter: BuildFilter,
) -> tuple[list[PreflightIssue], list[PreflightIssue]]:
    failures: list[PreflightIssue] = []
    warnings: list[PreflightIssue] = []

    parse_issues: list[str] = []

    # Handlers
    expected_handlers, expected_provider_types, parse_errors = _collect_handler_expectations(package_root, build_filter)
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.tools.handlers.registry import HandlerRegistry

        HandlerRegistry.reset_instance()
        handler_registry = HandlerRegistry.get_instance()
        loaded_handlers = set(handler_registry.list_types())
        loaded_provider_types = set(getattr(handler_registry, "_provider_type_map", {}).keys())

        _extend_registry_mismatch_failures(
            failures=failures,
            target="HandlerRegistry",
            expected=expected_handlers,
            loaded=loaded_handlers,
            missing_label="handler registrations",
            unexpected_label="handler registrations",
        )
        _extend_registry_mismatch_failures(
            failures=failures,
            target="HandlerRegistry(provider_types)",
            expected=expected_provider_types,
            loaded=loaded_provider_types,
            missing_label="provider_type mappings",
            unexpected_label="provider_type mappings",
        )
    except Exception as exc:
        failures.append(
            PreflightIssue(
                code="REGISTRY_INIT_FAILED",
                target="HandlerRegistry",
                message=f"{type(exc).__name__}: {exc}",
                details={"traceback": traceback.format_exc()},
            )
        )

    # Filters
    expected_filters, parse_errors = _collect_manifest_values(
        package_root / "core" / "context" / "filters",
        key="filter_type",
        build_filter=build_filter,
    )
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.core.context.filters.registry import FilterRegistry

        FilterRegistry.reset_instance()
        filter_registry = FilterRegistry.get_instance()
        loaded_filters = set(filter_registry.list_types())
        _extend_registry_mismatch_failures(
            failures=failures,
            target="FilterRegistry",
            expected=expected_filters,
            loaded=loaded_filters,
            missing_label="filter registrations",
            unexpected_label="filter registrations",
        )
    except Exception as exc:
        failures.append(
            PreflightIssue(
                code="REGISTRY_INIT_FAILED",
                target="FilterRegistry",
                message=f"{type(exc).__name__}: {exc}",
                details={"traceback": traceback.format_exc()},
            )
        )

    # Processor types
    expected_processor_types, parse_errors = _collect_manifest_values(
        package_root / "core" / "execution" / "processor_types",
        key="type_name",
        build_filter=build_filter,
        pattern="*/manifest.json",
    )
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry

        ProcessorTypeRegistry.reset_instance()
        processor_registry = ProcessorTypeRegistry.get_instance()
        loaded_processor_types = set(processor_registry.list_types())
        _extend_registry_mismatch_failures(
            failures=failures,
            target="ProcessorTypeRegistry",
            expected=expected_processor_types,
            loaded=loaded_processor_types,
            missing_label="processor types",
            unexpected_label="processor types",
        )
    except Exception as exc:
        failures.append(
            PreflightIssue(
                code="REGISTRY_INIT_FAILED",
                target="ProcessorTypeRegistry",
                message=f"{type(exc).__name__}: {exc}",
                details={"traceback": traceback.format_exc()},
            )
        )

    # Runtime ports use individually named manifests and lazy target imports.
    expected_ports, parse_errors = _collect_manifest_values(
        package_root / "core/runtime/ports/manifests",
        key="type_name",
        build_filter=build_filter,
        pattern="*.json",
    )
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.core.runtime.registry import RuntimePortRegistry

        RuntimePortRegistry.reset_instance()
        port_registry = RuntimePortRegistry.get_instance()
        _extend_registry_mismatch_failures(
            failures=failures,
            target="RuntimePortRegistry",
            expected=expected_ports,
            loaded=set(port_registry.list_types()),
            missing_label="runtime ports",
            unexpected_label="runtime ports",
        )
    except Exception as exc:
        failures.append(PreflightIssue(
            code="REGISTRY_INIT_FAILED", target="RuntimePortRegistry",
            message=f"{type(exc).__name__}: {exc}", details={"traceback": traceback.format_exc()},
        ))

    # LLM providers (base + profiles)
    expected_providers, parse_errors = _collect_manifest_values(
        package_root / "core" / "llm_direct" / "providers",
        key="provider",
        build_filter=build_filter,
    )
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry

        ProviderRegistry.reset_instance()
        provider_registry = ProviderRegistry.get_instance()
        loaded_providers = set(provider_registry.list_types())
        _extend_registry_mismatch_failures(
            failures=failures,
            target="ProviderRegistry",
            expected=expected_providers,
            loaded=loaded_providers,
            missing_label="providers/profiles",
            unexpected_label="providers/profiles",
        )
    except Exception as exc:
        failures.append(
            PreflightIssue(
                code="REGISTRY_INIT_FAILED",
                target="ProviderRegistry",
                message=f"{type(exc).__name__}: {exc}",
                details={"traceback": traceback.format_exc()},
            )
        )

    # Sessions
    expected_sessions, parse_errors = _collect_manifest_values(
        package_root / "core" / "sessions",
        key="type_name",
        build_filter=build_filter,
        pattern="*/manifest.json",
    )
    parse_issues.extend(parse_errors)
    try:
        from kait_os_main.core.sessions.registry import SessionRegistry

        SessionRegistry.reset_instance()
        session_registry = SessionRegistry.get_instance()
        loaded_sessions = set(session_registry.list_types())
        _extend_registry_mismatch_failures(
            failures=failures,
            target="SessionRegistry",
            expected=expected_sessions,
            loaded=loaded_sessions,
            missing_label="session types",
            unexpected_label="session types",
        )
    except Exception as exc:
        failures.append(
            PreflightIssue(
                code="REGISTRY_INIT_FAILED",
                target="SessionRegistry",
                message=f"{type(exc).__name__}: {exc}",
                details={"traceback": traceback.format_exc()},
            )
        )

    for parse_issue in parse_issues:
        failures.append(
            PreflightIssue(
                code="MANIFEST_PARSE_FAILED",
                target="manifest",
                message=parse_issue,
            )
        )

    return failures, warnings


def run_preflight(
    *,
    profile: BuildProfileResult,
    project_root: Path | None = None,
) -> PreflightResult:
    here = Path(__file__).resolve()
    root = project_root or here.parents[3]
    package_root = root / "kait_os_main"
    build_filter = _build_filter(root, profile)

    module_errors, module_warnings = _verify_profile_module_imports(profile, project_root=root)
    registry_errors, registry_warnings = _check_registry_manifest_alignment(package_root, build_filter)
    # Source imports/registry initialization can pass with omitted native modules.
    # Check the actual include-module input, not hiddenimports or transitive luck.
    port_modules, port_errors, _ = _collect_runtime_port_modules(package_root, build_filter)
    module_errors.extend(PreflightIssue(
        code="RUNTIME_PORT_MODULE_NOT_SELECTED", target=module,
        message="Runtime-port provider/target absent from native module_imports",
    ) for module in sorted(port_modules - set(profile.module_imports)))
    registry_errors.extend(PreflightIssue(
        code="RUNTIME_PORT_MANIFEST_INVALID", target="RuntimePortRegistry", message=error,
    ) for error in port_errors)

    result = PreflightResult(
        ok=(len(module_errors) + len(registry_errors) == 0),
        profile_name=str(profile.config.get("profile_name", "")),
        mode=str(profile.config.get("mode", "")),
        checked_modules=len(profile.module_imports),
        module_import_failures=module_errors,
        registry_failures=registry_errors,
        warnings=[*module_warnings, *registry_warnings],
    )
    return result


def write_preflight_report(result: PreflightResult, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result.to_payload(), ensure_ascii=False, indent=2), encoding="utf-8")


def _render_failure_summary(result: PreflightResult, max_items: int = 25) -> str:
    lines: list[str] = []
    lines.append("[Client Build Preflight] FAILED")
    lines.append(f"- profile: {result.profile_name} ({result.mode})")
    lines.append(f"- checked_modules: {result.checked_modules}")
    lines.append(f"- module_import_failures: {len(result.module_import_failures)}")
    lines.append(f"- registry_failures: {len(result.registry_failures)}")
    lines.append(f"- warnings: {len(result.warnings)}")

    all_errors = [*result.module_import_failures, *result.registry_failures]
    for issue in all_errors[:max_items]:
        lines.append(f"  - [{issue.code}] {issue.target}: {issue.message}")

    if len(all_errors) > max_items:
        lines.append(f"  - ... and {len(all_errors) - max_items} more errors")

    return "\n".join(lines)


def run_preflight_or_raise(
    *,
    profile: BuildProfileResult,
    project_root: Path | None = None,
    report_path: Path | None = None,
) -> PreflightResult:
    if profile.config.get('profile_name') == 'client_local':
        from kait_os_main.platforms.client.tokenizer_assets import PROVIDER, stage_tokenizer_assets, tokenizer_cache

        if PROVIDER not in profile.config.get('extra_hiddenimports', []):
            raise ValueError('Client tokenizer provider missing from explicit compiler inputs')
        # Registry and batch imports both prewarm encodings. Validate *before*
        # importing and expose only the verified copies to the child process.
        with tempfile.TemporaryDirectory(prefix='kct_') as folder:
            cache = Path(folder) / 'tokenizer'
            stage_tokenizer_assets(cache)
            with tokenizer_cache(cache):
                result = run_preflight(profile=profile, project_root=project_root)
    else:
        result = run_preflight(profile=profile, project_root=project_root)
    if report_path:
        write_preflight_report(result, report_path)
    if not result.ok:
        summary = _render_failure_summary(result)
        if report_path:
            summary += f"\n- report: {report_path}"
        raise RuntimeError(summary)
    return result


def _print_summary(result: PreflightResult) -> None:
    if result.ok:
        print("[Client Build Preflight] OK")
        print(f"- profile: {result.profile_name} ({result.mode})")
        print(f"- checked_modules: {result.checked_modules}")
        print(f"- warnings: {len(result.warnings)}")
        return
    print(_render_failure_summary(result))


def main() -> None:
    parser = argparse.ArgumentParser(description="KAIT Client Build Preflight")
    parser.add_argument("--config", default=None, help="Profile config path (json)")
    parser.add_argument("--mode", choices=["balanced", "full"], default=None)
    parser.add_argument("--report", default=None, help="Write preflight report JSON path")
    args = parser.parse_args()

    config_path = Path(args.config).resolve() if args.config else None
    profile = build_profile(config_path=config_path, mode_override=args.mode)
    report_path = Path(args.report).resolve() if args.report else None

    try:
        result = run_preflight_or_raise(profile=profile, report_path=report_path)
    except RuntimeError as exc:
        print(str(exc))
        raise SystemExit(1) from exc

    _print_summary(result)
    if report_path:
        print(f"- report: {report_path}")


if __name__ == "__main__":
    main()
