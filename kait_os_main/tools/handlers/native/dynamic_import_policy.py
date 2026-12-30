"""Dynamic native-handler import identity and failure classification."""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass
from types import ModuleType

STABLE_DYNAMIC_MODULE_ALIASES = {
    "tools.handlers.assets.handler": "kait_os_main.tools.handlers.assets.handler",
    "tools.handlers.filesystem": "kait_os_main.tools.handlers.filesystem",
    "tools.handlers.generate": "kait_os_main.tools.handlers.generate",
    "tools.handlers.planning.manager": "kait_os_main.tools.handlers.planning.manager",
    "tools.handlers.viewport.app.action": "kait_os_main.tools.handlers.viewport.app.action",
    "tools.handlers.computer_use.windows_native.manager": (
        "kait_os_main.tools.handlers.computer_use.windows_native.manager"
    ),
}

STABLE_CONTRACT_DEPENDENCY_VERSIONS = {
    "kait_os_main.tools.handlers.planning.manager": {
        "kait_os_main.tools.handlers.planning.scope": (
            "PLANNING_SCOPE_BINDING_CONTRACT_VERSION",
            2,
        ),
    },
}


@dataclass(frozen=True, slots=True)
class DynamicImportFailure:
    error_code: str
    error_message: str
    detail: dict[str, object]


def module_not_found_targets_request(
    error: ModuleNotFoundError,
    module_name: str,
) -> bool:
    """Return true only when the requested module/package itself is absent."""

    missing = str(error.name or "").strip()
    requested = str(module_name or "").strip()
    return bool(
        missing
        and requested
        and (missing == requested or requested.startswith(f"{missing}."))
    )


def canonical_dynamic_module_name(module_name: str) -> str:
    return STABLE_DYNAMIC_MODULE_ALIASES.get(module_name, module_name)


class StaleDynamicModuleContractError(ImportError):
    """A loaded dependency requires a parent-owned generation change."""


def validate_stable_contract_dependencies(target_module: str) -> None:
    """Reject stale loaded contracts without replacing modules or cached state."""

    for dependency_name, (version_attr, expected_version) in (
        STABLE_CONTRACT_DEPENDENCY_VERSIONS.get(target_module, {}).items()
    ):
        dependency = sys.modules.get(dependency_name)
        if not isinstance(dependency, ModuleType):
            continue
        raw_version = getattr(dependency, version_attr, 0)
        current_version = raw_version if isinstance(raw_version, int) else 0
        if current_version >= expected_version:
            continue
        raise StaleDynamicModuleContractError(
            f"Stale loaded dependency contract: "
            f"{dependency_name}.{version_attr}={raw_version!r}, "
            f"expected>={expected_version}; parent-owned runtime generation change required",
            name=dependency_name,
        )


def import_dynamic_module(module_name: str) -> ModuleType:
    """Resolve native handlers without request-time generation changes.

    Python owns loaded module identity. Runtime refresh owns plugin replacement;
    service/core/contract generation changes require a managed restart. Legacy
    manifest reload fields intentionally grant no import authority here.
    """
    resolved = canonical_dynamic_module_name(module_name)
    validate_stable_contract_dependencies(resolved)
    module = importlib.import_module(resolved)
    validate_stable_contract_dependencies(resolved)
    return module


def classify_dynamic_import_failure(
    error: ImportError,
    *,
    requested_module: str,
    resolved_module: str,
) -> DynamicImportFailure:
    detail: dict[str, object] = {
        "module": requested_module,
        "resolved_module": resolved_module,
        "exception_type": error.__class__.__name__,
        "exception_message": str(error),
    }
    message = str(error).strip() or f"Failed to import module: {requested_module}"
    if isinstance(error, StaleDynamicModuleContractError):
        detail["dependency_module"] = error.name
        return DynamicImportFailure("native_module_stale_generation", message, detail)
    if isinstance(error, ModuleNotFoundError):
        missing_module = str(error.name or "").strip()
        if missing_module:
            detail["missing_module"] = missing_module
        code = (
            "native_module_not_found"
            if module_not_found_targets_request(error, resolved_module)
            else "native_module_dependency_not_found"
        )
        return DynamicImportFailure(code, message, detail)
    return DynamicImportFailure("native_module_import_failed", message, detail)


__all__ = [
    "DynamicImportFailure",
    "STABLE_CONTRACT_DEPENDENCY_VERSIONS",
    "STABLE_DYNAMIC_MODULE_ALIASES",
    "classify_dynamic_import_failure",
    "canonical_dynamic_module_name",
    "import_dynamic_module",
    "module_not_found_targets_request",
    "StaleDynamicModuleContractError",
    "validate_stable_contract_dependencies",
]
