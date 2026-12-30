from __future__ import annotations

import os
import shutil
import stat
import string
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from kait_os_main.core.config import Config

RUNTIME_DIR_NAME = ".kait-runtime"

DEFAULT_RUNTIME_CLEANUP_FAMILIES = (
    "engine_trace",
    "staged_validate",
    "browser_use_cache",
    "python_bytecode_cache",
    "wsl_logs",
    "fs_snapshots_report",
)

REFERENCE_SENSITIVE_RUNTIME_CLEANUP_FAMILIES = (
    "browser_artifacts",
    "shell_tool_results",
)

OPERATOR_RUNTIME_CLEANUP_FAMILIES = (
    "locked_cleanup_quarantine",
)

ALL_RUNTIME_CLEANUP_FAMILIES = (
    *DEFAULT_RUNTIME_CLEANUP_FAMILIES,
    *REFERENCE_SENSITIVE_RUNTIME_CLEANUP_FAMILIES,
    *OPERATOR_RUNTIME_CLEANUP_FAMILIES,
)

_ENGINE_TRACE_PATTERNS = ("engine-problems-*.jsonl", "engine-observability-*.jsonl")
_ENGINE_TRACE_PROTECTED_NAMES = {
    "engine-problems.latest.jsonl",
    "engine-observability.latest.jsonl",
    "engine-problems.latest.path",
    "engine-observability.latest.path",
}


@dataclass(frozen=True)
class RuntimeArtifactCleanupPolicy:
    root: Path
    dry_run: bool = True
    families: tuple[str, ...] = DEFAULT_RUNTIME_CLEANUP_FAMILIES
    protect_files: tuple[Path, ...] = ()
    now: float = field(default_factory=time.time)
    engine_trace_retention_days: int = Config.RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS
    engine_trace_max_bytes: int = Config.RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB * 1024 * 1024
    shell_tool_results_retention_days: int = Config.RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_RETENTION_DAYS
    shell_tool_results_max_bytes: int = Config.RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_MAX_MB * 1024 * 1024
    browser_artifacts_retention_days: int = Config.RUNTIME_ARTIFACT_BROWSER_RETENTION_DAYS
    browser_artifacts_max_bytes: int = Config.RUNTIME_ARTIFACT_BROWSER_MAX_MB * 1024 * 1024
    staged_validate_retention_days: int = Config.RUNTIME_ARTIFACT_STAGED_VALIDATE_RETENTION_DAYS
    browser_use_cache_retention_days: int = Config.RUNTIME_ARTIFACT_BROWSER_USE_RETENTION_DAYS
    python_bytecode_retention_days: int = Config.RUNTIME_ARTIFACT_PYTHON_BYTECODE_RETENTION_DAYS
    python_bytecode_source_roots: tuple[Path, ...] = ()
    python_bytecode_max_bytes: int = Config.RUNTIME_ARTIFACT_PYTHON_BYTECODE_MAX_MB * 1024 * 1024
    locked_cleanup_quarantine_retention_days: int = Config.RUNTIME_ARTIFACT_LOCKED_QUARANTINE_RETENTION_DAYS
    wsl_log_retention_days: int = Config.RUNTIME_ARTIFACT_WSL_LOG_RETENTION_DAYS
    wsl_log_max_bytes: int = Config.RUNTIME_ARTIFACT_WSL_LOG_MAX_MB * 1024 * 1024

    @property
    def runtime_root(self) -> Path:
        return self.root / RUNTIME_DIR_NAME


def build_runtime_artifact_cleanup_policy(
    *,
    root: str | Path | None = None,
    dry_run: bool = True,
    families: Iterable[str] | None = None,
    protect_files: Iterable[str | Path] | None = None,
) -> RuntimeArtifactCleanupPolicy:
    resolved_root = Path(root or os.getenv("KAIT_ROOT") or Path.cwd()).resolve()
    selected_families = tuple(families or DEFAULT_RUNTIME_CLEANUP_FAMILIES)
    protected = tuple(Path(path).resolve() for path in (protect_files or ()))
    return RuntimeArtifactCleanupPolicy(
        root=resolved_root,
        dry_run=dry_run,
        families=selected_families,
        protect_files=protected,
    )


def cleanup_runtime_artifacts(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    runtime_root = policy.runtime_root.resolve()
    report: dict[str, Any] = {
        "root": str(policy.root),
        "runtime_root": str(runtime_root),
        "dry_run": policy.dry_run,
        "families": {},
        "total_deleted_count": 0,
        "total_freed_bytes": 0,
    }
    if not runtime_root.exists():
        return report

    runners = {
        "engine_trace": _cleanup_engine_traces,
        "staged_validate": _cleanup_staged_validate,
        "browser_artifacts": _cleanup_browser_artifacts,
        "browser_use_cache": _cleanup_browser_use_cache,
        "python_bytecode_cache": _cleanup_python_bytecode_cache,
        "shell_tool_results": _cleanup_shell_tool_results,
        "locked_cleanup_quarantine": _cleanup_locked_cleanup_quarantine,
        "wsl_logs": _cleanup_wsl_logs,
        "fs_snapshots_report": _report_fs_snapshots,
    }
    for family in policy.families:
        runner = runners.get(family)
        if runner is None:
            report["families"][family] = {
                "status": "unknown_family",
                "deleted_count": 0,
                "freed_bytes": 0,
            }
            continue
        family_report = runner(policy)
        report["families"][family] = family_report
        report["total_deleted_count"] += int(family_report.get("deleted_count") or 0)
        report["total_freed_bytes"] += int(family_report.get("freed_bytes") or 0)
    return report


def _cleanup_engine_traces(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    logs_dir = policy.runtime_root / "logs"
    protected = {
        _normalize_path(path)
        for path in (
            *policy.protect_files,
            _env_path("KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE"),
            _env_path("KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE"),
        )
        if path is not None
    }
    files: list[Path] = []
    for pattern in _ENGINE_TRACE_PATTERNS:
        files.extend(_iter_files(logs_dir, pattern=pattern))
    report = _cleanup_file_set(
        policy,
        family="engine_trace",
        files=files,
        retention_days=policy.engine_trace_retention_days,
        max_bytes=policy.engine_trace_max_bytes,
        protected_names=_ENGINE_TRACE_PROTECTED_NAMES,
        protected_paths=protected,
        delete_recent_for_budget=True,
    )
    # Sidecar lifetime follows the retired source, never an independent budget.
    # Keep live/recent locks: deleting a lock in use could split writer ownership.
    cutoff = policy.now - max(1, policy.engine_trace_retention_days) * 86400
    for pattern in _ENGINE_TRACE_PATTERNS:
        for sidecar in _iter_files(logs_dir, pattern=pattern + ".lock"):
            source = sidecar.with_suffix("")
            if source.exists() or _normalize_path(source) in protected or source.name in _ENGINE_TRACE_PROTECTED_NAMES:
                continue
            if _mtime(sidecar) < cutoff:
                _delete_path(policy, report, sidecar, reason="expired_orphan_trace_lock")
    return report


def _cleanup_shell_tool_results(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    root = policy.runtime_root / "shell" / "tool-results"
    return _cleanup_file_set(
        policy,
        family="shell_tool_results",
        files=list(_iter_files(root)),
        retention_days=policy.shell_tool_results_retention_days,
        max_bytes=policy.shell_tool_results_max_bytes,
        protected_names=set(),
        protected_paths=set(),
        delete_recent_for_budget=False,
    )


def _cleanup_browser_artifacts(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    browser_root = policy.runtime_root / "browser"
    report = _empty_family_report("browser_artifacts")
    screenshots_root = browser_root / "screenshots"
    report = _merge_family_reports(
        report,
        _cleanup_directory_children(
            policy,
            family="browser_artifacts",
            root=screenshots_root,
            retention_days=policy.browser_artifacts_retention_days,
            max_bytes=policy.browser_artifacts_max_bytes,
            delete_recent_for_budget=False,
        ),
    )
    for child_name in ("asset-captures", "downloads"):
        report = _merge_family_reports(
            report,
            _cleanup_directory_children(
                policy,
                family="browser_artifacts",
                root=browser_root / child_name,
                retention_days=policy.browser_artifacts_retention_days,
                max_bytes=policy.browser_artifacts_max_bytes,
                delete_recent_for_budget=False,
            ),
        )
    return report


def _cleanup_browser_use_cache(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    root = policy.runtime_root / "browser_use"
    return _cleanup_directory_children(
        policy,
        family="browser_use_cache",
        root=root,
        retention_days=policy.browser_use_cache_retention_days,
        max_bytes=None,
        delete_recent_for_budget=False,
    )


def _cleanup_staged_validate(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    root = policy.runtime_root / "staged-validate"
    return _cleanup_directory_children(
        policy,
        family="staged_validate",
        root=root,
        retention_days=policy.staged_validate_retention_days,
        max_bytes=None,
        delete_recent_for_budget=False,
    )


def _cleanup_python_bytecode_cache(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    """Delete expired bytecode mirror branches whose source directory no longer exists.

    ``PYTHONPYCACHEPREFIX`` mirrors absolute source paths below the cache root. The
    drive letter is not reliably retained on Windows, so a mirror branch is treated
    as live when the corresponding relative directory exists on *any* mounted drive.
    This intentionally prefers false-positive retention over deleting the active
    canonical generation. Recent missing-source branches are retained for rollback.
    """

    root = policy.runtime_root / "generated" / "python-bytecode"
    report = _empty_family_report("python_bytecode_cache")
    report.update(
        {
            "protected_current_generation_count": 0,
            "recent_missing_source_count": 0,
            "source_probe_error_count": 0,
            "source_roots": [],
        }
    )
    if not root.exists() or not root.is_dir() or root.is_symlink():
        return report

    source_roots = _python_bytecode_source_roots(policy)
    report["source_roots"] = [str(path) for path in source_roots]
    if not source_roots:
        report["status"] = "skipped_no_source_roots"
        return report

    cutoff = policy.now - (max(1, policy.python_bytecode_retention_days) * 86400)

    def visit(cache_dir: Path, relative_dir: Path) -> None:
        try:
            children = list(cache_dir.iterdir())
        except OSError as exc:
            report["errors"].append({"path": str(cache_dir), "error": f"{type(exc).__name__}: {exc}"})
            return

        for child in children:
            report["scanned_count"] += 1
            if child.is_symlink():
                report["skipped_symlink_count"] += 1
                continue
            if not child.is_dir():
                # Individual .pyc names do not provide a lossless source-file
                # mapping; directory generations are the safe cleanup boundary.
                report["protected_count"] += 1
                continue

            child_relative = relative_dir / child.name
            source_state = _source_directory_state(source_roots, child_relative)
            if source_state == "exists":
                report["protected_current_generation_count"] += 1
                visit(child, child_relative)
                continue
            if source_state == "unknown":
                report["source_probe_error_count"] += 1
                report["protected_count"] += 1
                continue

            latest_mtime, size_bytes = _path_tree_stats(child)
            if latest_mtime < cutoff:
                _delete_path(
                    policy,
                    report,
                    child,
                    reason="expired_missing_source",
                    size_bytes=size_bytes,
                )
            else:
                report["recent_missing_source_count"] += 1
                report["protected_count"] += 1

    visit(root, Path())

    # Age-based expiry never removes a branch whose source still exists, so a live
    # repository grows this cache without bound (observed: 1.7 GB in 2 days against
    # a 14-day retention). Bytecode is regenerable, so once the cache exceeds its
    # byte budget, evict the least recently written live branches until it fits.
    # Only top-level mirror branches are eviction units: each mirrors a source tree,
    # so a partial subtree is never deleted while its siblings stay.
    max_bytes = max(0, int(policy.python_bytecode_max_bytes or 0))
    report["max_bytes"] = max_bytes
    if max_bytes:
        live_branches: list[tuple[Path, float, int]] = []
        try:
            top_children = [child for child in root.iterdir() if child.is_dir() and not child.is_symlink()]
        except OSError as exc:
            report["errors"].append({"path": str(root), "error": f"{type(exc).__name__}: {exc}"})
            top_children = []
        for child in top_children:
            if _source_directory_state(source_roots, Path(child.name)) != "exists":
                continue
            latest_mtime, size_bytes = _path_tree_stats(child)
            live_branches.append((child, latest_mtime, size_bytes))
        live_total = sum(size for _, _, size in live_branches)
        report["live_bytes"] = live_total
        if live_total > max_bytes:
            for child, _, size_bytes in sorted(live_branches, key=lambda row: row[1]):
                if live_total <= max_bytes:
                    break
                if _delete_path(
                    policy,
                    report,
                    child,
                    reason="bytecode_cache_over_budget",
                    size_bytes=size_bytes,
                ):
                    live_total -= size_bytes

    return report


def _cleanup_locked_cleanup_quarantine(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    """Retry exact deletion-approved residuals isolated from repository roots.

    This family is deliberately operator-only and is not invoked by either startup
    launcher. Admission into the quarantine is the deletion decision; retention only
    controls how long a newly isolated residual is left untouched before retry.
    """

    root = policy.runtime_root / "locked-cleanup-quarantine"
    report = _empty_family_report("locked_cleanup_quarantine")
    if not root.exists() or not root.is_dir() or root.is_symlink():
        return report

    cutoff = policy.now - (max(0, policy.locked_cleanup_quarantine_retention_days) * 86400)
    try:
        children = list(root.iterdir())
    except OSError as exc:
        report["status"] = "blocked"
        report["errors"].append({"path": str(root), "error": f"{type(exc).__name__}: {exc}"})
        return report

    for child in children:
        report["scanned_count"] += 1
        if child.is_symlink():
            report["skipped_symlink_count"] += 1
            continue
        latest_mtime, size_bytes = _path_tree_stats(child)
        if latest_mtime > cutoff:
            report["protected_count"] += 1
            continue
        _delete_path(
            policy,
            report,
            child,
            reason="quarantined_deletion_retry",
            size_bytes=size_bytes,
        )

    if report["errors"]:
        report["status"] = "partial_failure" if report["deleted_count"] else "blocked"
    return report


def _cleanup_wsl_logs(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    wsl_root = policy.runtime_root / "wsl"
    state_file = wsl_root / "start-kait-wsl-state.tsv"
    if _wsl_state_has_live_processes(state_file):
        report = _empty_family_report("wsl_logs")
        report["status"] = "skipped_live_processes"
        return report
    return _cleanup_file_set(
        policy,
        family="wsl_logs",
        files=list(_iter_files(wsl_root / "logs", pattern="*.log")),
        retention_days=policy.wsl_log_retention_days,
        max_bytes=policy.wsl_log_max_bytes,
        protected_names=set(),
        protected_paths=set(),
        delete_recent_for_budget=False,
    )


def _report_fs_snapshots(policy: RuntimeArtifactCleanupPolicy) -> dict[str, Any]:
    root = policy.runtime_root / "fs_snapshots"
    report = _empty_family_report("fs_snapshots_report")
    report["status"] = "protected_report_only"
    report["scanned_count"] = 0
    report["protected_bytes"] = 0
    if not root.exists():
        return report
    for child in _iter_direct_children(root):
        report["scanned_count"] += 1
        report["protected_bytes"] += _path_size_bytes(child)
    return report


def _cleanup_file_set(
    policy: RuntimeArtifactCleanupPolicy,
    *,
    family: str,
    files: list[Path],
    retention_days: int,
    max_bytes: int | None,
    protected_names: set[str],
    protected_paths: set[str],
    delete_recent_for_budget: bool,
) -> dict[str, Any]:
    report = _empty_family_report(family)
    cutoff = policy.now - (max(1, retention_days) * 86400)
    candidates: list[Path] = []
    retained: list[Path] = []
    for path in files:
        report["scanned_count"] += 1
        if _is_protected_file(path, protected_names=protected_names, protected_paths=protected_paths):
            report["protected_count"] += 1
            retained.append(path)
            continue
        if _mtime(path) < cutoff:
            candidates.append(path)
        else:
            retained.append(path)

    for path in sorted(candidates, key=lambda item: (_mtime(item), str(item))):
        _delete_path(policy, report, path, reason="expired")

    if max_bytes is None:
        return report

    planned_paths = {_normalize_path(path) for path in candidates}
    remaining = [
        path
        for path in files
        if path.exists()
        and not _is_protected_file(path, protected_names=protected_names, protected_paths=protected_paths)
        and _normalize_path(path) not in planned_paths
    ]
    total_bytes = sum(_path_size_bytes(path) for path in remaining)
    report["retained_bytes_before_budget"] = total_bytes
    if total_bytes <= max_bytes:
        return report

    for path in sorted(remaining, key=lambda item: (_mtime(item), str(item))):
        if total_bytes <= max_bytes:
            break
        if not delete_recent_for_budget and _mtime(path) >= cutoff:
            report["over_budget_recent_protected_count"] += 1
            continue
        size = _path_size_bytes(path)
        deleted = _delete_path(policy, report, path, reason="over_budget")
        if deleted:
            total_bytes -= size
    report["retained_bytes_after_budget"] = max(0, total_bytes)
    return report


def _cleanup_directory_children(
    policy: RuntimeArtifactCleanupPolicy,
    *,
    family: str,
    root: Path,
    retention_days: int,
    max_bytes: int | None,
    delete_recent_for_budget: bool,
) -> dict[str, Any]:
    report = _empty_family_report(family)
    if not root.exists():
        return report
    cutoff = policy.now - (max(1, retention_days) * 86400)
    children = list(_iter_direct_children(root))
    remaining: list[Path] = []
    for child in children:
        report["scanned_count"] += 1
        child_mtime = _max_mtime(child)
        if child_mtime < cutoff:
            _delete_path(policy, report, child, reason="expired")
        else:
            remaining.append(child)

    if max_bytes is None:
        return report

    total_bytes = sum(_path_size_bytes(path) for path in remaining if path.exists())
    report["retained_bytes_before_budget"] = total_bytes
    if total_bytes <= max_bytes:
        return report
    for child in sorted(remaining, key=lambda item: (_max_mtime(item), str(item))):
        if total_bytes <= max_bytes:
            break
        if not delete_recent_for_budget and _max_mtime(child) >= cutoff:
            report["over_budget_recent_protected_count"] += 1
            continue
        size = _path_size_bytes(child)
        deleted = _delete_path(policy, report, child, reason="over_budget")
        if deleted:
            total_bytes -= size
    report["retained_bytes_after_budget"] = max(0, total_bytes)
    return report


def _delete_path(
    policy: RuntimeArtifactCleanupPolicy,
    report: dict[str, Any],
    path: Path,
    *,
    reason: str,
    size_bytes: int | None = None,
) -> bool:
    try:
        resolved = path.resolve(strict=False)
    except Exception as exc:
        report["errors"].append({"path": str(path), "error": f"resolve_failed: {exc}"})
        return False
    runtime_root = policy.runtime_root.resolve(strict=False)
    if not _is_relative_to(resolved, runtime_root):
        report["errors"].append({"path": str(path), "error": "outside_runtime_root"})
        return False
    if path.is_symlink():
        report["skipped_symlink_count"] += 1
        return False
    size = _path_size_bytes(path) if size_bytes is None else max(0, int(size_bytes))
    report["planned_count"] += 1
    report["planned_bytes"] += size
    report["deleted_paths"].append({"path": str(path), "bytes": size, "reason": reason})
    if policy.dry_run:
        return True
    try:
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
        report["deleted_count"] += 1
        report["freed_bytes"] += size
        return True
    except Exception as exc:
        report["errors"].append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
        return False


def _empty_family_report(family: str) -> dict[str, Any]:
    return {
        "family": family,
        "status": "ok",
        "scanned_count": 0,
        "planned_count": 0,
        "planned_bytes": 0,
        "deleted_count": 0,
        "freed_bytes": 0,
        "protected_count": 0,
        "skipped_symlink_count": 0,
        "over_budget_recent_protected_count": 0,
        "deleted_paths": [],
        "errors": [],
    }


def _merge_family_reports(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for key in (
        "scanned_count",
        "planned_count",
        "planned_bytes",
        "deleted_count",
        "freed_bytes",
        "protected_count",
        "skipped_symlink_count",
        "over_budget_recent_protected_count",
    ):
        base[key] = int(base.get(key) or 0) + int(extra.get(key) or 0)
    base.setdefault("deleted_paths", []).extend(extra.get("deleted_paths") or [])
    base.setdefault("errors", []).extend(extra.get("errors") or [])
    if extra.get("status") not in {None, "ok"}:
        base["status"] = extra["status"]
    return base


def _iter_files(root: Path, *, pattern: str = "*") -> Iterable[Path]:
    if not root.exists() or not root.is_dir() or root.is_symlink():
        return ()
    return (
        path
        for path in root.glob(pattern)
        if path.exists() and path.is_file() and not path.is_symlink()
    )


def _iter_direct_children(root: Path) -> Iterable[Path]:
    if not root.exists() or not root.is_dir() or root.is_symlink():
        return ()
    return (path for path in root.iterdir() if not path.is_symlink())


def _is_protected_file(path: Path, *, protected_names: set[str], protected_paths: set[str]) -> bool:
    if path.name in protected_names:
        return True
    return _normalize_path(path) in protected_paths


def _env_path(name: str) -> Path | None:
    raw = os.getenv(name)
    return Path(raw).resolve() if raw else None


def _normalize_path(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _max_mtime(path: Path) -> float:
    if not path.exists():
        return 0.0
    if path.is_file():
        return _mtime(path)
    latest = _mtime(path)
    try:
        for child in path.rglob("*"):
            if child.is_symlink():
                continue
            latest = max(latest, _mtime(child))
    except OSError:
        pass
    return latest


def _path_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return int(path.stat().st_size)
        except OSError:
            return 0
    total = 0
    try:
        for child in path.rglob("*"):
            if child.is_file() and not child.is_symlink():
                try:
                    total += int(child.stat().st_size)
                except OSError:
                    continue
    except OSError:
        return total
    return total


def _python_bytecode_source_roots(policy: RuntimeArtifactCleanupPolicy) -> tuple[Path, ...]:
    if policy.python_bytecode_source_roots:
        return tuple(Path(path).resolve(strict=False) for path in policy.python_bytecode_source_roots)
    if os.name == "nt":
        return tuple(
            Path(f"{letter}:\\")
            for letter in string.ascii_uppercase
            if Path(f"{letter}:\\").exists()
        )
    return (Path("/"),)


def _source_directory_state(source_roots: tuple[Path, ...], relative_dir: Path) -> str:
    had_probe_error = False
    for source_root in source_roots:
        source_path = source_root / relative_dir
        try:
            mode = source_path.stat().st_mode
        except FileNotFoundError:
            continue
        except OSError:
            had_probe_error = True
            continue
        if stat.S_ISDIR(mode):
            return "exists"
    return "unknown" if had_probe_error else "missing"


def _path_tree_stats(path: Path) -> tuple[float, int]:
    """Return latest mtime and apparent file bytes without following symlinks."""

    latest = 0.0
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            if current.is_symlink():
                continue
            current_stat = current.stat()
            latest = max(latest, float(current_stat.st_mtime))
            if current.is_dir():
                with os.scandir(current) as entries:
                    stack.extend(Path(entry.path) for entry in entries)
            else:
                total += int(current_stat.st_size)
        except OSError:
            continue
    return latest, total


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _wsl_state_has_live_processes(state_file: Path) -> bool:
    if not state_file.exists() or os.name == "nt":
        return False
    try:
        lines = state_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].strip().isdigit():
            continue
        pid = int(parts[1].strip())
        if _pid_is_running(pid):
            return True
    return False


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
