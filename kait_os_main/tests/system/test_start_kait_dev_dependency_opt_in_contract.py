"""Contract: the launcher installs runtime dependencies only.

A new user's first launch runs `pip install -e .`, which already resolves
kait_os_main/requirements.txt through pyproject's dynamic dependencies. The
launcher also installed kait_os_main/requirements-dev.txt unconditionally
(pytest, black, mypy, mkdocs, ipython, bandit, safety, ...), which added
hundreds of packages and minutes to the first run for no runtime benefit.

Developer tooling is now opt-in via -IncludeDevDependencies, and dev-only
manifest edits no longer invalidate the runtime dependency stamp.
"""

from __future__ import annotations

import re
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[3] / "Start-KAIT.ps1").read_text(encoding="utf-8")


def _function_body(name: str) -> str:
    start = SOURCE.index(f"function {name} {{")
    # Functions in this launcher close with a line that is exactly "}"
    end = SOURCE.index("\n}\n", start)
    return SOURCE[start:end]


def test_dev_dependencies_switch_is_declared() -> None:
    assert "[switch]$IncludeDevDependencies," in SOURCE


def test_backend_dependency_install_accepts_the_switch() -> None:
    body = _function_body("Invoke-KaitBackendDependencyInstall")
    assert "[switch]$IncludeDevDependencies" in body


def test_dev_requirements_install_is_gated_by_the_switch() -> None:
    body = _function_body("Invoke-KaitBackendDependencyInstall")
    assert "requirements-dev.txt" in body
    # The pip install of dev requirements must sit inside the opt-in branch.
    gate = body.index("if ($IncludeDevDependencies) {")
    dev_install = body.index("& $Python -m pip install -r $devRequirements")
    assert gate < dev_install, "dev requirements install must be inside the opt-in branch"
    # Runtime install stays unconditional.
    runtime_install = body.index("& $Python -m pip install -e .")
    assert runtime_install < gate, "runtime install must not depend on the dev switch"


def test_runtime_dependency_digest_excludes_dev_requirements() -> None:
    body = _function_body("Ensure-BackendDependencies")
    manifest_block = body[body.index("$manifestPaths = @(") : body.index("$manifestDigest =")]
    assert "requirements.txt" in manifest_block
    assert "requirements-dev.txt" not in manifest_block


def test_both_install_call_sites_forward_the_switch() -> None:
    body = _function_body("Ensure-BackendDependencies")
    calls = re.findall(r"Invoke-KaitBackendDependencyInstall[^\n]*", body)
    assert len(calls) == 2, calls
    for call in calls:
        assert "-IncludeDevDependencies:$IncludeDevDependencies" in call, call


def test_manual_install_hint_marks_dev_requirements_optional() -> None:
    body = _function_body("Ensure-BackendDependencies")
    hint_lines = [line for line in body.splitlines() if "requirements-dev.txt" in line and "pip install" in line]
    assert hint_lines, "manual install hint for dev requirements disappeared"
    for line in hint_lines:
        assert "optional" in line.lower(), line
