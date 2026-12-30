from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from kait_os_main.core.runtime.service_ports import get_filesystem


def _choose_probe_path(*, allowed_paths: list[str], active_directories: dict[str, Any]) -> str:
    primary = active_directories.get("primary")
    if isinstance(primary, str) and primary.strip():
        return primary.strip()
    if allowed_paths:
        return str(allowed_paths[0])
    return "."


async def _await_with_timeout(coro, timeout_seconds: float):
    return await asyncio.wait_for(coro, timeout=max(0.02, float(timeout_seconds)))


def _assess_policy_runtime_consistency(*, unrestricted: bool, probes: dict[str, str]) -> bool:
    observed = [probes.get(key, "skip") for key in ("list", "glob", "search") if probes.get(key) != "skip"]
    if not observed:
        return True
    if unrestricted and any(state == "fail" for state in observed):
        return False
    if "ok" in observed and "fail" in observed:
        return False
    if probes.get("list") == "ok" and probes.get("glob") == "fail":
        return False
    return True


async def collect_fs_health_probe(
    *,
    context: dict[str, Any],
    allowed_paths: list[str],
    active_directories: dict[str, Any],
    unrestricted: bool,
    timeout_seconds: float,
) -> dict[str, Any]:
    probe_path_text = _choose_probe_path(allowed_paths=allowed_paths, active_directories=active_directories)
    probe_path = Path(probe_path_text)
    fs = get_filesystem(context)

    probes: dict[str, str] = {
        "list": "skip",
        "read": "skip",
        "search": "skip",
        "glob": "skip",
    }
    errors: list[str] = []
    entries: list[Path] = []
    glob_entries: list[Path] = []

    try:
        entries = list(await _await_with_timeout(fs.iterdir(probe_path), timeout_seconds))
        probes["list"] = "ok"
    except Exception as error:
        probes["list"] = "fail"
        errors.append(f"list:{type(error).__name__}")

    try:
        glob_entries = list(await _await_with_timeout(fs.glob(probe_path, "*", recursive=False), timeout_seconds))
        probes["glob"] = "ok"
    except Exception as error:
        probes["glob"] = "fail"
        errors.append(f"glob:{type(error).__name__}")

    file_candidate: Path | None = None
    for item in (entries or glob_entries)[:20]:
        try:
            if await _await_with_timeout(fs.is_file(item), timeout_seconds):
                file_candidate = item
                break
        except Exception:
            continue

    if file_candidate is not None:
        try:
            await _await_with_timeout(fs.read_text(file_candidate, encoding="utf-8", errors="ignore"), timeout_seconds)
            probes["read"] = "ok"
        except Exception as error:
            probes["read"] = "fail"
            errors.append(f"read:{type(error).__name__}")
    elif probes["list"] == "ok":
        probes["read"] = "skip"

    if probes["read"] == "ok":
        probes["search"] = "ok"
    elif probes["list"] == "ok" and probes["glob"] == "ok":
        probes["search"] = "ok"
    elif probes["list"] == "fail" and probes["glob"] == "fail":
        probes["search"] = "fail"
    else:
        probes["search"] = "skip"

    consistency = _assess_policy_runtime_consistency(unrestricted=unrestricted, probes=probes)
    result: dict[str, Any] = {
        "executed": True,
        "probe_path": str(probe_path),
        "probes": probes,
        "policy_runtime_consistency": consistency,
    }
    if errors:
        result["errors"] = errors[:6]
    return result


__all__ = [
    "collect_fs_health_probe",
]

