from __future__ import annotations

import re
from typing import Any

_MODULE_NOT_FOUND_RE = re.compile(
    r"(?:ModuleNotFoundError|ImportError):\s*No module named\s+(?P<quote>['\"]?)(?P<module>[^'\"\s]+)(?P=quote)"
)
_KNOWN_IMPORT_DISTRIBUTIONS = {
    "pil": "Pillow",
}


def build_python_dependency_recovery(
    *,
    stderr_text: str,
    command_exit_code: int | None = None,
    execution_language: str | None,
    interpreter_reference: str | None,
    interpreter_executable: str | None,
    effective_cwd: str | None,
) -> dict[str, Any] | None:
    # Output text is diagnostic evidence, never installation or replay authority.
    if type(command_exit_code) is not int or command_exit_code <= 0:
        return None
    if str(execution_language or "").strip().lower() != "python":
        return None
    lines = stderr_text.rstrip().splitlines()
    match = _MODULE_NOT_FOUND_RE.fullmatch(lines[-1].strip()) if lines else None
    if match is None:
        return None

    import_name = str(match.group("module") or "").strip()
    if not import_name:
        return None

    current_executable = str(interpreter_executable or "").strip() or None
    reference = str(interpreter_reference or "").strip() or None
    package_name = _KNOWN_IMPORT_DISTRIBUTIONS.get(import_name.split(".", 1)[0].lower())
    package_name_resolved = package_name is not None
    recovery: dict[str, Any] = {
        "kind": "python_missing_module",
        "import_name": import_name,
        "automatic_install": False,
        "recommended_action": "inspect_project_environment",
        "next_step": (
            "Treat this as an environment problem first, not a reason to abandon the approach. "
            "Check which Python ran and what dependencies the project declares, without changing the environment. "
            "Prefer an existing project environment that can import the module. If installation is needed, "
            "confirm the distribution and isolated target; never install based on the import name alone. "
            "Install explicitly through the normal tool gate, requesting approval only if required. "
            "Verify the import and retry the original task "
            "in that environment when it is safe to rerun."
        ),
        "environment_mismatch": False,
        "package_name_status": "resolved" if package_name_resolved else "unresolved",
    }
    if package_name:
        recovery["package_name"] = package_name
    environment: dict[str, Any] = {
        "cwd": effective_cwd,
        "python_executable": current_executable,
        "interpreter_reference": reference,
    }
    recovery["environment"] = {key: value for key, value in environment.items() if value}
    return recovery


__all__ = ["build_python_dependency_recovery"]
