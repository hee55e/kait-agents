"""Action-oriented filesystem discovery surface built on existing public handlers."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from anyio import CapacityLimiter

from kait_os_main.tools.handlers.common.handler_io import TRACE_ID_FIELDS, extract_trace_id
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
    build_tool_background_task_ack,
)
from kait_os_main.core.filesystem import (
    FileService,
    build_exclude_matcher,
    build_workspace_index_policy_fingerprint,
    get_workspace_index_service,
)
from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
    emit_tool_background_task_terminal_notification,
)
from kait_os_main.tools.processing.schema_utils import resolve_schema_refs
from kait_os_main.utils.json_utils import safe_json_dumps

try:
    from kait_os_main.core.llm_direct.utils.contracts import extract_flat_action_contract
except ImportError:  # pragma: no cover - runtime tools may import this package as top-level ``tools``.
    from core.llm_direct.utils.contracts import extract_flat_action_contract
from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest

from .contracts import (
    FS_CONTRACT_META_KEY,
    attach_contract_meta,
    attach_contract_meta_with_guard,
    compact_filesystem_result_for_display,
    filesystem_public_handler,
    prune_filesystem_null_values,
    start_timer,
)
from .core.limits import build_limit_guard
from .core.params import normalize_common_params, resolve_handler_invocation
from .option_contract import (
    build_option_group_contract,
    option_group_keys,
    option_group_names,
    validate_canonical_options_contract,
)
from .reading.directory import directory_tree as _directory_tree
from .reading.directory import list_allowed_directories as _list_allowed_directories
from .reading.directory import list_directory as _list_directory
from .search.public import glob_files as _glob_files
from .search.public import grep as _grep
from .search.common import (
    normalize_exclude_patterns,
    workspace_index_exclude_patterns,
    workspace_index_query_exclude_patterns,
)
from .search.runtime import resolve_search_policy_root, search_admission
from .validation_errors import validation_error_envelope, validation_error_payload

DISCOVERY_VISIBLE_ACTIONS: tuple[str, ...] = (
    "roots",
    "list",
    "names",
    "content",
    "regex",
    "tree",
    "index",
    "relations",
    "job_status",
)
DISCOVERY_DEFAULT_VIEW = "compact"
DISCOVERY_LEGACY_ROOT_CONFIG_KEY_PATHS: dict[str, str] = {
    "view": "options.output.view",
    "max_output_chars": "options.output.max_output_chars",
    "search_preset": "options.search.posture",
    "profile": "options.search.posture",
    "time_budget_ms": "options.guardrails.time_budget_ms",
    "max_results": "options.guardrails.max_results",
}
DISCOVERY_LEGACY_ROOT_CONFIG_KEYS = frozenset(DISCOVERY_LEGACY_ROOT_CONFIG_KEY_PATHS.keys())
_DISCOVERY_SAFE_ROOT_OPTION_BRIDGES = frozenset({"max_results"})
DISCOVERY_OUTPUT_MODES = frozenset({"matches", "files", "count"})
_TRACE_FIELDS = frozenset(TRACE_ID_FIELDS)
_SEARCH_INTERNAL_KEYS = frozenset({"search_preset", "profile"})
_DISCOVERY_HIDDEN_EXCLUDE_PATTERNS = (".*", ".*/**", "**/.*", "**/.*/**")

_FilesystemHandler = Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[dict[str, Any]]]
_LIST_ALLOWED_DIRECTORIES_HANDLER: _FilesystemHandler = getattr(_list_allowed_directories, "__wrapped__", _list_allowed_directories)
_LIST_DIRECTORY_HANDLER: _FilesystemHandler = getattr(_list_directory, "__wrapped__", _list_directory)
_GLOB_HANDLER: _FilesystemHandler = getattr(_glob_files, "__wrapped__", _glob_files)
_GREP_HANDLER: _FilesystemHandler = getattr(_grep, "__wrapped__", _grep)
_TREE_HANDLER: _FilesystemHandler = getattr(_directory_tree, "__wrapped__", _directory_tree)
_DISCOVERY_PRIMITIVE_HANDLER_DEFAULTS: tuple[_FilesystemHandler, ...] = (
    _LIST_DIRECTORY_HANDLER,
    _GLOB_HANDLER,
    _GREP_HANDLER,
    _TREE_HANDLER,
)


def _discovery_primitive_handlers_are_default() -> bool:
    return (
        _LIST_DIRECTORY_HANDLER,
        _GLOB_HANDLER,
        _GREP_HANDLER,
        _TREE_HANDLER,
    ) == _DISCOVERY_PRIMITIVE_HANDLER_DEFAULTS


def _index_diagnostics(result: Any, *, live_verified: bool) -> dict[str, Any]:
    snapshot = result.snapshot
    return {
        "source": "workspace_path_index_v1",
        "state": "fresh" if result.usable else str(snapshot.status),
        "root_identity": str(snapshot.scope_key),
        "revision": int(snapshot.generation),
        "entry_count": int(snapshot.entry_count),
        "complete": bool(snapshot.complete),
        "fresh": bool(snapshot.fresh),
        "live_verified": bool(live_verified),
        "watcher_active": bool(snapshot.watcher_active),
    }


async def _resolve_index_query_root(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> tuple[Any, Path | None]:
    file_service = FileService.from_context(context)
    try:
        root = await file_service.resolve_path_checked(
            str(forwarded.get("path", ".")),
            require_exists=True,
            require_dir=True,
        )
    except Exception:
        return file_service, None
    if PureWindowsPath(str(root)).parent == PureWindowsPath(str(root)) or PurePosixPath(str(root)).parent == PurePosixPath(str(root)):
        return file_service, None
    return file_service, root

_DISCOVERY_ROOT_SEARCH_ADMISSION = {
    "browsable": True,
    "searchable": True,
    "admission": "bounded_names_only",
    "required": [
        "name_pattern",
        "recursive=true",
        "max_depth",
        "options.guardrails.max_results",
        "options.guardrails.time_budget_ms",
    ],
    "override_available": False,
}

_DISCOVERY_ASYNC_JOBS: dict[str, dict[str, Any]] = {}
_DISCOVERY_ASYNC_JOB_MAX_RESULTS = 1000
_DISCOVERY_ASYNC_JOB_TIME_BUDGET_MS = 120_000
# Bound the in-memory async-job registry so it cannot grow without limit over a
# long session — each terminal job otherwise pins a full-view (>=1000-item)
# result forever, climbing the local backend RSS into machine-wide memory
# pressure/swap.  Terminal jobs are evicted from memory by age (TTL) and count
# (LRU); their result stays on disk via the persisted snapshot, so late status
# polls still resolve via _load_persisted_async_job.
_DISCOVERY_ASYNC_JOB_MEMORY_TTL_SECONDS = 600.0
_DISCOVERY_ASYNC_JOB_MAX_RETAINED = 32


def _bounded_env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


# Background deep discovery is recovery work, not foreground interaction work.
# Give it a separate one-at-a-time I/O budget so several timed-out requests do
# not fan out into simultaneous full-tree scans and starve the Desktop renderer.
_DISCOVERY_BACKGROUND_IO_CONCURRENCY = _bounded_env_int(
    "KAIT_DISCOVERY_BACKGROUND_IO_CONCURRENCY",
    1,
    minimum=1,
    maximum=16,
)
_DISCOVERY_BACKGROUND_IO_LIMITER = CapacityLimiter(_DISCOVERY_BACKGROUND_IO_CONCURRENCY)

# Persisted snapshots are a recovery/read aid, never the live task authority.
# Bound their TEMP footprint by both age and bytes. Cleanup is rate-limited so
# starting a job does not itself cause repeated directory scans.
_DISCOVERY_ASYNC_JOB_RETENTION_DAYS = _bounded_env_int(
    "KAIT_DISCOVERY_JOB_RETENTION_DAYS",
    7,
    minimum=1,
    maximum=365,
)
_DISCOVERY_ASYNC_JOB_RETENTION_MAX_BYTES = _bounded_env_int(
    "KAIT_DISCOVERY_JOB_RETENTION_MAX_MB",
    256,
    minimum=16,
    maximum=1024 * 1024,
) * 1024 * 1024
_DISCOVERY_ASYNC_JOB_CLEANUP_INTERVAL_SECONDS = _bounded_env_int(
    "KAIT_DISCOVERY_JOB_CLEANUP_INTERVAL_SECONDS",
    300,
    minimum=0,
    maximum=86_400,
)
_DISCOVERY_ASYNC_JOB_LAST_CLEANUP_MONOTONIC = 0.0
_DISCOVERY_ASYNC_JOB_DIR = Path(
    os.environ.get("KAIT_DISCOVERY_ASYNC_JOB_DIR")
    or os.environ.get("KAIT_DISCOVERY_JOB_DIR")
    or Path(tempfile.gettempdir()) / "kait_discovery_jobs"
)
_DISCOVERY_BACKGROUND_ELIGIBLE_ACTIONS = frozenset({"content", "regex", "tree"})

# Owner policy (2026-08-13): Discovery must never infer background execution
# from posture, budget, timeout, or result shape. The existing async job/status
# contract remains available only when the caller explicitly sets background=true.


def _evict_stale_async_jobs() -> None:
    """Evict terminal (completed/failed) async-discovery jobs from the in-memory
    registry by age (TTL) and count (LRU) to bound RSS.  RUNNING jobs are never
    evicted (they own the live asyncio.Task); terminal results remain on disk via
    the persisted snapshot, so late status polls still resolve via
    _load_persisted_async_job.
    """
    now = time.time()
    terminal: list[tuple[str, float]] = []
    for jid, job in list(_DISCOVERY_ASYNC_JOBS.items()):
        if not isinstance(job, dict):
            continue
        if str(job.get("status") or "") not in ("completed", "failed"):
            continue
        completed_at = job.get("completed_at")
        terminal.append(
            (jid, float(completed_at) if isinstance(completed_at, (int, float)) else 0.0)
        )
    # Age-based (TTL) eviction.
    if _DISCOVERY_ASYNC_JOB_MEMORY_TTL_SECONDS > 0:
        for jid, done_at in terminal:
            if done_at and (now - done_at) >= _DISCOVERY_ASYNC_JOB_MEMORY_TTL_SECONDS:
                _DISCOVERY_ASYNC_JOBS.pop(jid, None)
    # Count-based (LRU) eviction: keep only the newest N terminal jobs in memory.
    remaining = [(jid, done_at) for jid, done_at in terminal if jid in _DISCOVERY_ASYNC_JOBS]
    overflow = len(remaining) - _DISCOVERY_ASYNC_JOB_MAX_RETAINED
    if overflow > 0:
        remaining.sort(key=lambda item: item[1])  # oldest completion first
        for jid, _done_at in remaining[:overflow]:
            _DISCOVERY_ASYNC_JOBS.pop(jid, None)


def _cleanup_persisted_async_jobs(
    *,
    protect_job_ids: set[str] | None = None,
    force: bool = False,
) -> dict[str, int]:
    """Bound discovery TEMP snapshots without crossing the configured root.

    Files outside ``_DISCOVERY_ASYNC_JOB_DIR`` and non-discovery files are never
    candidates. The cleanup is best-effort because snapshots are recovery aids;
    a cleanup error must not make the foreground tool fail.
    """

    global _DISCOVERY_ASYNC_JOB_LAST_CLEANUP_MONOTONIC

    now_monotonic = time.monotonic()
    if (
        not force
        and _DISCOVERY_ASYNC_JOB_CLEANUP_INTERVAL_SECONDS > 0
        and now_monotonic - _DISCOVERY_ASYNC_JOB_LAST_CLEANUP_MONOTONIC
        < _DISCOVERY_ASYNC_JOB_CLEANUP_INTERVAL_SECONDS
    ):
        return {"deleted_count": 0, "deleted_bytes": 0, "retained_bytes": 0}
    _DISCOVERY_ASYNC_JOB_LAST_CLEANUP_MONOTONIC = now_monotonic

    protected_paths = {
        _discovery_async_job_path(job_id).resolve(strict=False)
        for job_id in (protect_job_ids or set())
    }
    try:
        root = _DISCOVERY_ASYNC_JOB_DIR.resolve(strict=False)
        if not root.is_dir():
            return {"deleted_count": 0, "deleted_bytes": 0, "retained_bytes": 0}
        candidates: list[tuple[Path, float, int]] = []
        for path in root.glob("discovery_*.json"):
            resolved = path.resolve(strict=False)
            if resolved.parent != root or resolved in protected_paths:
                continue
            try:
                stat = resolved.stat()
            except OSError:
                continue
            candidates.append((resolved, float(stat.st_mtime), max(0, int(stat.st_size))))
    except OSError:
        return {"deleted_count": 0, "deleted_bytes": 0, "retained_bytes": 0}

    deleted_count = 0
    deleted_bytes = 0
    cutoff = time.time() - (_DISCOVERY_ASYNC_JOB_RETENTION_DAYS * 86_400)
    retained: list[tuple[Path, float, int]] = []

    def _delete(path: Path, size: int) -> bool:
        nonlocal deleted_count, deleted_bytes
        try:
            path.unlink()
        except OSError:
            return False
        deleted_count += 1
        deleted_bytes += size
        return True

    for path, modified_at, size in candidates:
        if modified_at < cutoff and _delete(path, size):
            continue
        retained.append((path, modified_at, size))

    retained_bytes = sum(item[2] for item in retained)
    if retained_bytes > _DISCOVERY_ASYNC_JOB_RETENTION_MAX_BYTES:
        retained.sort(key=lambda item: item[1])
        for path, _modified_at, size in retained:
            if retained_bytes <= _DISCOVERY_ASYNC_JOB_RETENTION_MAX_BYTES:
                break
            if _delete(path, size):
                retained_bytes -= size

    return {
        "deleted_count": deleted_count,
        "deleted_bytes": deleted_bytes,
        "retained_bytes": max(0, retained_bytes),
    }


def _resolve_public_response_view(params: dict[str, Any] | None) -> str:
    payload = params if isinstance(params, dict) else {}
    raw_view = None
    options = payload.get("options")
    if isinstance(options, dict):
        output_options = options.get("output")
        if isinstance(output_options, dict):
            raw_view = output_options.get("view")

    if raw_view is None:
        root_output = payload.get("output")
        if isinstance(root_output, dict):
            raw_view = root_output.get("view")

    view = str(raw_view if raw_view is not None else DISCOVERY_DEFAULT_VIEW).strip().lower()
    return "full" if view == "full" else DISCOVERY_DEFAULT_VIEW


_DISCOVERY_PUBLIC_INTERNAL_KEYS = frozenset({"strategy", "executed_tools", "hint"})
_DISCOVERY_STATUS_RUNTIME_KEYS = frozenset({
    "tool_task_id",
    "tool_name",
    "contract_version",
    "terminal_journal_event",
    "terminal_result_delivery",
    "created_at",
    "completed_at",
    "process_id",
    "params",
    "background_io_budget",
    "terminal_notification",
    "terminal_notification_error",
})


def _strip_discovery_action_data_duplicates(result: dict[str, Any]) -> dict[str, Any]:
    """Remove duplicate primitive fields and annotate root capability semantics."""
    if not isinstance(result, dict) or not isinstance(result.get("data"), dict):
        return result
    action = str(result.get("action") or "")
    data = dict(result["data"])
    if action == "roots":
        directories = data.get("directories")
        if isinstance(directories, list):
            annotated_directories: list[Any] = []
            for item in directories:
                if not isinstance(item, dict):
                    annotated_directories.append(item)
                    continue
                annotated = dict(item)
                path = _safe_path_label(annotated.get("path"))
                root_like = bool(
                    path
                    and (
                        PureWindowsPath(path).parent == PureWindowsPath(path)
                        or PurePosixPath(path).parent == PurePosixPath(path)
                    )
                )
                annotated["browsable"] = True
                annotated["searchable"] = True
                annotated["search_admission"] = "bounded_names_only" if root_like else "standard"
                if root_like:
                    annotated["search_guardrails_required"] = list(
                        _DISCOVERY_ROOT_SEARCH_ADMISSION["required"]
                    )
                annotated_directories.append(annotated)
            data["directories"] = annotated_directories
        data["root_search_admission"] = dict(_DISCOVERY_ROOT_SEARCH_ADMISSION)
    if action == "roots":
        data.pop("message", None)
    result["data"] = data
    return result


def _strip_discovery_public_internal_keys(result: dict[str, Any]) -> dict[str, Any]:
    """Keep public discovery results focused on outcome evidence.

    Primitive routing details remain implementation/debug facts, not action output.
    Status retains the canonical ``job_id`` handle and result/result_summary while
    dropping duplicated generic task identity and persistence/runtime bookkeeping.
    """
    if not isinstance(result, dict):
        return result
    public = dict(result)
    for key in _DISCOVERY_PUBLIC_INTERNAL_KEYS:
        public.pop(key, None)
    if public.get("action") == "job_status" and isinstance(public.get("data"), dict):
        status_data = dict(public["data"])
        for key in _DISCOVERY_STATUS_RUNTIME_KEYS:
            status_data.pop(key, None)
        public["data"] = status_data
    if public.get("success") is False and isinstance(public.get("error"), dict):
        error = dict(public["error"])
        if error.get("code") == "FS_SCOPE_TOO_BROAD" and isinstance(error.get("detail"), dict):
            detail = dict(error["detail"])
            # Allowed-root ACL inventory does not explain broad-search admission
            # and overwhelms the actionable retry contract on normal screens.
            detail.pop("allowed_roots_summary", None)
            error["detail"] = detail
        public["error"] = error
    return _strip_discovery_action_data_duplicates(public)


def _finalize_public_discovery_result(envelope: dict[str, Any], *, response_view: str) -> dict[str, Any]:
    if response_view == "full":
        full = prune_filesystem_null_values(envelope)
        if isinstance(full, dict):
            return _strip_discovery_public_internal_keys(full)
        return full
    compact = compact_filesystem_result_for_display(envelope)
    if isinstance(compact, dict):
        return _strip_discovery_public_internal_keys(compact)
    return compact


_DISCOVERY_PRIMITIVE_CUSTOM_EXCLUDE_ZERO_WARNING = (
    "No matches were returned with custom exclude_patterns applied. "
    "If this is unexpected, retry once without those custom exclude_patterns to verify filtering."
)


def _normalize_discovery_exclude_policy_warnings(
    envelope: dict[str, Any],
    *,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Relabel primitive exclude warnings with Discovery-owned provenance.

    Discovery generates exclude_patterns internally from include_all/include_hidden;
    they are not caller-supplied custom patterns. Keep the useful zero-result caveat,
    but do not misattribute generated policy to the caller.
    """
    if not isinstance(envelope, dict) or not isinstance(envelope.get("meta"), dict):
        return envelope
    meta = dict(envelope["meta"])
    warnings = list(meta.get("warnings") or [])
    if _DISCOVERY_PRIMITIVE_CUSTOM_EXCLUDE_ZERO_WARNING not in warnings:
        return envelope

    include_all = bool(params.get("include_all", False))
    include_hidden = bool(params.get("include_hidden", False))
    replacement = _default_excludes_zero_warning(
        broad_excludes_active=not include_all,
        hidden_excludes_active=not include_hidden,
    )

    meta["warnings"] = [
        replacement if warning == _DISCOVERY_PRIMITIVE_CUSTOM_EXCLUDE_ZERO_WARNING else warning
        for warning in warnings
    ]
    normalized = dict(envelope)
    normalized["meta"] = meta
    return normalized


@lru_cache(maxsize=1)
def _load_discovery_schema_contract() -> dict[str, Any]:
    manifest_path = find_utcp_tool_manifest("discovery")
    if manifest_path is None:
        raise RuntimeError("discovery manifest not found")

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    inputs = manifest.get("inputs") or {}
    resolved_inputs = resolve_schema_refs(inputs, root_schema=inputs) or inputs
    root_props = resolved_inputs.get("properties") or {}
    options_props = (root_props.get("options") or {}).get("properties") or {}
    option_groups = build_option_group_contract(options_props)
    search_keys = option_group_keys(option_groups, "search")
    guardrail_keys = option_group_keys(option_groups, "guardrails")
    output_keys = option_group_keys(option_groups, "output")
    flattened_runtime_keys = guardrail_keys | output_keys | _SEARCH_INTERNAL_KEYS

    action_specs: dict[str, dict[str, Any]] = {}
    field_defaults: dict[str, list[Any]] = {}
    field_minimums: dict[str, list[Any]] = {}
    decorator_allowed_params = set(root_props.keys()) | set(flattened_runtime_keys)

    action_contract = extract_flat_action_contract(manifest) or extract_flat_action_contract(resolved_inputs)
    if action_contract is not None:
        discriminator = str(action_contract.get("discriminator") or "action")
        actions = action_contract.get("actions") or {}
        for action, spec in actions.items():
            if not isinstance(action, str) or not action or not isinstance(spec, dict):
                continue
            fields = [str(field) for field in (spec.get("fields") or []) if str(field)]
            public_fields = frozenset([discriminator, *fields])
            for key in public_fields:
                value = root_props.get(key)
                if not isinstance(value, dict):
                    continue
                if "default" in value:
                    field_defaults.setdefault(str(key), []).append(value.get("default"))
                if "minimum" in value:
                    field_minimums.setdefault(str(key), []).append(value.get("minimum"))
            decorator_allowed_params.update(public_fields)
            action_specs[action] = {
                "public_fields": public_fields,
                "allowed_fields": public_fields | flattened_runtime_keys,
                "required_fields": tuple(
                    str(field)
                    for field in (spec.get("required") or [])
                    if str(field) and str(field) != discriminator
                ),
            }
    else:
        for branch in resolved_inputs.get("oneOf") or []:
            props = branch.get("properties") or {}
            action = (props.get("action") or {}).get("const")
            if not isinstance(action, str) or not action:
                continue

            public_fields = frozenset(str(key) for key in props.keys() if str(key))
            for key, value in props.items():
                if not isinstance(value, dict):
                    continue
                if "default" in value:
                    field_defaults.setdefault(str(key), []).append(value.get("default"))
                if "minimum" in value:
                    field_minimums.setdefault(str(key), []).append(value.get("minimum"))
            decorator_allowed_params.update(public_fields)
            action_specs[action] = {
                "public_fields": public_fields,
                "allowed_fields": public_fields | flattened_runtime_keys,
                "required_fields": tuple(
                    str(field)
                    for field in (branch.get("required") or [])
                    if str(field) and str(field) != "action"
                ),
            }

    return {
        "search_keys": search_keys,
        "guardrail_keys": guardrail_keys,
        "output_keys": output_keys,
        "option_group_names": option_group_names(option_groups),
        "option_groups": option_groups,
        "action_specs": action_specs,
        "field_defaults": field_defaults,
        "field_minimums": field_minimums,
        "decorator_allowed_params": tuple(sorted(str(key) for key in decorator_allowed_params if str(key))),
    }


_DISCOVERY_SCHEMA_CONTRACT = _load_discovery_schema_contract()
_DISCOVERY_DECORATOR_ALLOWED_PARAMS: tuple[str, ...] = _DISCOVERY_SCHEMA_CONTRACT["decorator_allowed_params"]
_DISCOVERY_ALL_PUBLIC_FIELDS = frozenset(
    field
    for action_spec in _DISCOVERY_SCHEMA_CONTRACT["action_specs"].values()
    for field in action_spec["public_fields"]
)


_DISCOVERY_TASK_WAKE_CONTEXT_KEYS = (
    "execution_id",
    "current_execution_id",
    "tool_call_id",
    "tool_name",
    "processor_id",
    "session_id",
    "ai_instance_id",
    "user_id",
)


def _copy_discovery_task_wake_context_values(wake_context: dict[str, Any], source: dict[str, Any] | None) -> None:
    if not isinstance(source, dict):
        return
    for key in _DISCOVERY_TASK_WAKE_CONTEXT_KEYS:
        value = source.get(key)
        if value not in (None, ""):
            wake_context[key] = value


def _build_discovery_task_wake_context(context: dict[str, Any] | None) -> dict[str, Any]:
    wake_context: dict[str, Any] = {}
    _copy_discovery_task_wake_context_values(wake_context, context)
    from kait_os_main.tools.tool_context import get_tool_execution_context

    runtime_tool_context = get_tool_execution_context() or {}
    _copy_discovery_task_wake_context_values(wake_context, runtime_tool_context)
    return wake_context


def _is_explicit_background_requested(*, action: str | None, params: dict[str, Any]) -> bool:
    return action in _DISCOVERY_BACKGROUND_ELIGIBLE_ACTIONS and params.get("background") is True


def _build_discovery_background_start_ack(*, action: str, job_start: dict[str, Any]) -> dict[str, Any]:
    job_id = str(job_start.get("job_id") or "").strip()
    ack = build_tool_background_task_ack(
        tool_task_id=job_id,
        tool_name="discovery",
        handle_field="job_id",
        handle_id=job_id,
        message=(
            "Discovery is running in explicitly requested background mode; terminal compact result will auto-wake when available. "
            "Use discovery(action='job_status', job_id='<job_id>') only for manual inspection, recovery, or additional detail."
        ),
    )
    ack["action"] = action
    ack["job_id"] = job_id
    ack["background_reason"] = str(job_start.get("reason") or "explicit_background_requested")
    ack["manual_inspection"] = {"action": "job_status", "job_id": job_id, "role": "manual_inspection_recovery_detail"}
    return ack


def _safe_path_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text


def _preferred_discovery_scope_label(data: dict[str, Any]) -> str | None:
    """Prefer an absolute primitive scope over lossy relative aliases such as '.'."""
    labels = [
        label
        for label in (
            _safe_path_label(data.get("scan_scope")),
            _safe_path_label(data.get("base_path")),
            _safe_path_label(data.get("path")),
        )
        if label
    ]
    for label in labels:
        if PureWindowsPath(label).is_absolute() or PurePosixPath(label).is_absolute():
            return label
    return labels[0] if labels else None


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _has_meaningful_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_meaningful_value(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_has_meaningful_value(item) for item in value)
    return True


def _matches_declared_default(*, field: str, value: Any) -> bool:
    for default in _DISCOVERY_SCHEMA_CONTRACT.get("field_defaults", {}).get(field, []):
        if value == default:
            return True
    for minimum in _DISCOVERY_SCHEMA_CONTRACT.get("field_minimums", {}).get(field, []):
        if value == minimum:
            return True
        try:
            if float(value) == float(minimum):
                return True
        except (TypeError, ValueError):
            continue
    # Some action-owned fields intentionally have no JSON Schema default because
    # their runtime default is action-local.  When flattened provider schemas
    # inject these neutral values into other action calls, treating them as
    # structural no-ops keeps normal model output successful without spending
    # payload budget on ignored-field warnings.
    if field == "output_mode" and value == "files":
        return True
    return False


def _coerce_optional_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = int(value)
    except Exception:
        return None
    return number if number > 0 else None


def _coerce_output_mode(value: Any, *, default: str) -> str:
    normalized = str(value or default).strip().lower()
    if normalized in DISCOVERY_OUTPUT_MODES:
        return normalized
    return ""


def _split_payload_meta(payload: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    body = dict(payload or {})
    meta = body.pop(FS_CONTRACT_META_KEY, None)
    return body, meta if isinstance(meta, dict) else {}


def _copy_queue_wait_diagnostic(target: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """Preserve shared search admission timing across Discovery composition."""

    queue_wait_ms = source.get("queue_wait_ms")
    if isinstance(queue_wait_ms, int) and not isinstance(queue_wait_ms, bool) and queue_wait_ms >= 0:
        target["queue_wait_ms"] = queue_wait_ms
    return target


def _is_raw_filesystem_failure(payload: Any) -> bool:
    """Recognize both legacy primitive errors and normalized filesystem failures."""
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False:
        return True
    return bool(payload.get("error") or payload.get("error_code"))


def _raw_failure_for_outer_normalizer(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert an inner normalized failure to the primitive error shape owned here."""
    if not isinstance(payload, dict) or payload.get("success") is not False:
        return payload
    error_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    message = str(
        error_obj.get("message")
        or payload.get("error_message")
        or "Filesystem handler failed"
    )
    normalized = {
        "error": message,
        "error_code": str(
            error_obj.get("code")
            or payload.get("error_code")
            or "FS_INTERNAL_ERROR"
        ),
    }
    for key in ("field", "path", "reason", "retryable", "hint", "next_action", "remediation"):
        value = error_obj.get(key, payload.get(key))
        if value not in (None, "", {}, []):
            normalized[key] = value
    detail = error_obj.get("detail") or payload.get("detail")
    if detail not in (None, "", {}, []):
        normalized["detail"] = detail
    return normalized


def _merge_unique_strings(*groups: list[str] | None) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for item in list(group or []):
            text = str(item or "").strip()
            if text and text not in merged:
                merged.append(text)
    return merged


def _dedupe_error_detail(detail: Any, *, error_obj: dict[str, Any]) -> Any:
    if not isinstance(detail, dict):
        return detail
    compact = dict(detail)
    for key, error_key in (
        ("message", "message"),
        ("error", "message"),
        ("error_message", "message"),
        ("error_code", "code"),
        ("code", "code"),
        ("hint", "hint"),
        ("remediation", "remediation"),
        ("next_action", "next_action"),
    ):
        if key in compact and compact.get(key) == error_obj.get(error_key):
            compact.pop(key, None)
    return {k: v for k, v in compact.items() if v not in (None, "", {}, [])}


def _canonicalize_discovery_failure(envelope: dict[str, Any]) -> dict[str, Any]:
    """Discovery compact failures expose one canonical error owner.

    The raw filesystem envelope still has legacy top-level error_code/error_message/meta
    for full/debug paths. Discovery's model-facing action wrapper should not repeat
    the same code/message/detail at multiple public locations.
    """
    if not isinstance(envelope, dict) or envelope.get("success") is not False:
        return envelope

    error_obj = envelope.get("error")
    if not isinstance(error_obj, dict):
        error_obj = {
            "code": envelope.get("error_code"),
            "message": envelope.get("error_message") or str(envelope.get("error") or "Discovery error"),
        }

    code = error_obj.get("code") or error_obj.get("error_code") or envelope.get("error_code")
    message = error_obj.get("message") or envelope.get("error_message") or "Discovery error"
    compact_error: dict[str, Any] = {"code": code, "message": message}

    for key in ("field", "path", "reason", "retriable", "hint", "next_action", "remediation", "allowed_fields", "unexpected_fields"):
        value = error_obj.get(key, envelope.get(key))
        if value not in (None, "", {}, []):
            compact_error[key] = value

    detail = error_obj.get("detail")
    if detail in (None, "", {}, []):
        detail = envelope.get("detail") or envelope.get("data")
    detail = _dedupe_error_detail(detail, error_obj=compact_error)
    if detail not in (None, "", {}, []):
        compact_error["detail"] = detail

    canonical: dict[str, Any] = {"success": False, "error": compact_error}
    for key in ("action", "strategy", "executed_tools"):
        value = envelope.get(key)
        if value not in (None, "", {}, []):
            canonical[key] = value
    if bool(envelope.get("truncated")):
        canonical["truncated"] = True
    return canonical


def _field_missing_reason(params: dict[str, Any], field: str) -> str:
    if field not in params:
        return "missing"
    value = params.get(field)
    if value is None:
        return "null"
    if isinstance(value, str) and not value.strip():
        return "empty_string"
    return "empty"


def _integer_range_error(*, action: str, field: str, provided: Any, minimum: int, maximum: int) -> dict[str, Any]:
    return validation_error_payload(
        message=f"Action '{action}' requires {field} between {minimum} and {maximum}.",
        detail={
            "field": field,
            "action": action,
            "provided": provided,
            "minimum": minimum,
            "maximum": maximum,
        },
        hint=f"Use {field}={minimum}..{maximum}.",
    )


def _apply_discovery_exclude_policy(
    params: dict[str, Any],
    *,
    forwarded: dict[str, Any],
) -> dict[str, Any]:
    """Apply broad-scan generated/dependency excludes plus hidden policy.

    This is intentionally scoped to discovery/search/index-style surfaces.
    Explicit path reads remain outside this helper, and include_all disables only
    broad generated/dependency defaults.
    """
    include_all = bool(forwarded.get("include_all", False))
    custom_excludes = forwarded.get("exclude_patterns", params.get("exclude_patterns"))
    exclude_patterns = normalize_exclude_patterns(include_all, custom_excludes)
    if not bool(forwarded.get("include_hidden", False)):
        for pattern in _DISCOVERY_HIDDEN_EXCLUDE_PATTERNS:
            if pattern not in exclude_patterns:
                exclude_patterns.append(pattern)
    params["exclude_patterns"] = exclude_patterns
    if include_all:
        params["include_all"] = True
    return params


def _normalize_recursive_name_pattern(pattern: Any) -> str:
    text = str(pattern or "").strip().replace("\\", "/")
    if not text:
        return text
    if text.startswith("**/") or "/" in text:
        return text
    return f"**/{text}"


def _canonicalize_flat_discovery_options(params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(params or {})
    options = normalized.get("options")
    canonical_options = dict(options) if isinstance(options, dict) else {}

    moved: list[str] = []
    group_by_key: dict[str, str] = {}
    for key in _DISCOVERY_SCHEMA_CONTRACT.get("guardrail_keys", frozenset()):
        group_by_key[str(key)] = "guardrails"
    for key in _DISCOVERY_SCHEMA_CONTRACT.get("output_keys", frozenset()):
        group_by_key[str(key)] = "output"
    for key in _DISCOVERY_SCHEMA_CONTRACT.get("search_keys", frozenset()):
        group_by_key[str(key)] = "search"

    for key, group_name in sorted(group_by_key.items()):
        if key not in canonical_options:
            continue
        value = canonical_options.pop(key)
        group_value = canonical_options.get(group_name)
        group = dict(group_value) if isinstance(group_value, dict) else {}
        group.setdefault(key, value)
        canonical_options[group_name] = group
        moved.append(f"options.{key}->options.{group_name}.{key}")

    for group_name in sorted(_DISCOVERY_SCHEMA_CONTRACT.get("option_group_names", frozenset())):
        if group_name not in normalized:
            continue
        root_group_value = normalized.pop(group_name)
        existing_group_value = canonical_options.get(group_name)
        if isinstance(root_group_value, dict) and isinstance(existing_group_value, dict):
            merged_group = dict(root_group_value)
            merged_group.update(existing_group_value)
            canonical_options[group_name] = merged_group
        elif existing_group_value is None:
            canonical_options[group_name] = root_group_value
        moved.append(f"{group_name}->options.{group_name}")

    for key in sorted(_DISCOVERY_SAFE_ROOT_OPTION_BRIDGES):
        canonical_path = DISCOVERY_LEGACY_ROOT_CONFIG_KEY_PATHS[key]
        if key not in normalized or not _has_meaningful_value(normalized.get(key)):
            continue
        _, group_name, field_name = canonical_path.split(".", 2)
        group_value = canonical_options.get(group_name)
        group = dict(group_value) if isinstance(group_value, dict) else {}
        if field_name in group and group.get(field_name) != normalized.get(key):
            continue
        group.setdefault(field_name, normalized.pop(key))
        canonical_options[group_name] = group
        moved.append(f"{key}->{canonical_path}")

    if canonical_options or moved:
        normalized["options"] = canonical_options
    return normalized, moved


def _canonicalize_misbound_discovery_action_options(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(params or {})
    options_value = normalized.get("options")
    if not isinstance(options_value, dict):
        return normalized, []

    options = dict(options_value)
    moved: list[str] = []

    if action == "roots":
        # roots enumerates configured base paths; it performs no filesystem search
        # and has no result-page guardrail. Provider-shaped flat schemas can still
        # populate shared search/guardrail groups (including foreign keys such as
        # search.file). Prune those non-applicable groups before strict canonical
        # validation so a roots intent does not fail on search grammar it cannot use.
        options.pop("search", None)
        options.pop("guardrails", None)

    # Provider-shaped payloads can accidentally place action-owned fields inside
    # options. Keep options as the guardrails/output/search SSOT, but recover
    # action fields from options before canonical options validation.  When a
    # top-level action field is already present it remains the owner; the stale
    # options copy is pruned silently rather than overriding user-visible intent
    # or leaking a warning about an ignored duplicate.
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"].get(action) or {}
    action_owned_option_fields = {
        field
        for field in action_spec.get("public_fields", frozenset())
        if field not in {"action", "options"}
    }
    if action in {"content", "regex", "tree"}:
        # `recursive=true` is a safe no-op alias for always-recursive search and
        # max-depth tree scans. It is intentionally not a canonical options
        # group, so unwrap it before options validation and let the action-alias
        # normalizer consume it silently.
        action_owned_option_fields.add("recursive")

    for key in sorted(action_owned_option_fields):
        if key not in options:
            continue
        value = options.pop(key, None)
        if key in normalized:
            continue
        normalized[key] = value
        moved.append(f"options.{key}->{key}")

    if options:
        normalized["options"] = options
    else:
        normalized.pop("options", None)
    return normalized, moved


def _canonicalize_discovery_action_aliases(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(params or {})
    moved: list[str] = []

    if action == "names" and "pattern" in normalized and _has_meaningful_value(normalized.get("pattern")):
        if _has_meaningful_value(normalized.get("name_pattern")) and normalized.get("name_pattern") != normalized.get("pattern"):
            return normalized, moved
        normalized.setdefault("name_pattern", normalized.pop("pattern"))
        moved.append("pattern->name_pattern")

    if action == "names" and "recursive" in normalized:
        recursive_value = normalized.get("recursive")
        if recursive_value in (True, None):
            normalized.pop("recursive", None)


    if action == "names" and "output_mode" in normalized:
        output_mode_value = normalized.get("output_mode")
        if str(output_mode_value or "").strip().lower() == "matches" or not _has_meaningful_value(output_mode_value):
            normalized.pop("output_mode", None)


    if action == "list" and _has_meaningful_value(normalized.get("name_pattern")):
        moved.append("action=list+name_pattern->names")

    if action in {"content", "regex"} and "recursive" in normalized:
        recursive_value = normalized.get("recursive")
        if recursive_value in (True, None) or not _has_meaningful_value(recursive_value):
            normalized.pop("recursive", None)


    if action == "tree" and "recursive" in normalized:
        recursive_value = normalized.get("recursive")
        if recursive_value in (True, None) or not _has_meaningful_value(recursive_value):
            normalized.pop("recursive", None)


    return normalized, moved


def _promote_discovery_output_controls_for_decorator(params: dict[str, Any]) -> dict[str, Any]:
    """Expose canonical options.output controls to the shared filesystem wrapper.

    `discovery` owns the nested public options shape, while
    filesystem_public_handler reads output controls from top-level fields.
    Copying the canonical values here keeps options.output as the public SSOT
    and restores wrapper-owned view/output cap behavior.
    """

    normalized = dict(params or {})
    options = normalized.get("options")
    if not isinstance(options, dict):
        return normalized
    output_options = options.get("output")
    if not isinstance(output_options, dict):
        return normalized

    for key in ("view", "max_output_chars"):
        if key in normalized or not _has_meaningful_value(output_options.get(key)):
            continue
        normalized[key] = output_options.get(key)
    return normalized


def _flatten_discovery_search_options(params: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(params or {})
    options = normalized.get("options")
    if not isinstance(options, dict):
        return normalized

    search_options = options.get("search")
    if not isinstance(search_options, dict):
        return normalized

    posture = search_options.get("posture")
    if posture is None:
        return normalized

    normalized.setdefault("search_preset", posture)
    normalized.setdefault("profile", posture)
    return normalized


def _unexpected_action_fields_error(
    *,
    action: str,
    unexpected: list[str],
    public_fields: frozenset[str],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if action == "job_status" and "path" in unexpected:
        provided_path = (params or {}).get("path") if isinstance(params, dict) else None
        return validation_error_payload(
            message="Action 'job_status' inspects discovery background jobs and requires job_id; it does not inspect filesystem paths.",
            detail={
                "field": "job_id",
                "action": action,
                "provided_path": provided_path,
                "unexpected_fields": unexpected,
                "required_fields": ["job_id"],
                "job_status_scope": "discovery_background_job",
                "path_actions": ["list", "names", "content", "regex", "tree"],
            },
            hint="Use discovery(action='job_status', job_id='<job_id>') for background-job inspection. For filesystem path metadata use file_ops(action='stat', path='<path>'); use discovery list/tree for browsing.",
        )

    return validation_error_payload(
        message=(
            f"Action '{action}' only accepts its dedicated discovery argument set. "
            f"Unexpected field(s): {', '.join(unexpected)}."
        ),
        detail={
            "field": "action",
            "action": action,
            "unexpected_fields": unexpected,
            "allowed_fields": sorted(field for field in public_fields if field not in {"action", "options"}),
        },
        hint="Remove fields that belong to other discovery actions and retry with one action grammar at a time.",
    )


def _validate_legacy_root_config_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    unexpected = sorted(
        key
        for key in params.keys()
        if key in DISCOVERY_LEGACY_ROOT_CONFIG_KEYS and _has_meaningful_value(params.get(key))
    )
    if not unexpected:
        return None

    return validation_error_payload(
        message=(
            f"Action '{action}' only accepts common discovery controls under options. "
            f"Unexpected root-level field(s): {', '.join(unexpected)}."
        ),
        detail={
            "field": unexpected[0],
            "action": action,
            "unexpected_fields": unexpected,
            "canonical_paths": {
                field: DISCOVERY_LEGACY_ROOT_CONFIG_KEY_PATHS[field]
                for field in unexpected
            },
        },
        hint="Move shared settings into options.search.*, options.guardrails.*, or options.output.* and retry.",
    )


def _validate_canonical_options(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    option_groups = _DISCOVERY_SCHEMA_CONTRACT["option_groups"]
    if action == "roots":
        option_groups = {
            "output": option_groups.get("output", {}),
        }
    return validate_canonical_options_contract(
        params=params,
        action=action,
        tool_name="discovery",
        option_groups=option_groups,
    )


def _classify_unexpected_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[list[str], list[str]]:
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    foreign_public_fields: list[str] = []
    unknown_fields: list[str] = []

    for key in params.keys():
        if key in public_fields or key in _TRACE_FIELDS:
            continue
        if key in _DISCOVERY_ALL_PUBLIC_FIELDS:
            value = params.get(key)
            if _has_meaningful_value(value) and not _matches_declared_default(field=key, value=value):
                foreign_public_fields.append(key)
            continue
        unknown_fields.append(key)

    return sorted(foreign_public_fields), sorted(unknown_fields)


def _validate_action_field_ownership(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    foreign_public_fields, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    if unknown_fields:
        return None, _unexpected_action_fields_error(
            action=action,
            unexpected=unknown_fields,
            public_fields=public_fields,
            params=params,
        )

    if foreign_public_fields:
        return None, _unexpected_action_fields_error(
            action=action,
            unexpected=foreign_public_fields,
            public_fields=public_fields,
            params=params,
        )

    return dict(params), None


def _merge_discovery_meta_warnings(
    envelope: dict[str, Any],
    warnings: list[str] | None,
) -> dict[str, Any]:
    if not isinstance(envelope, dict) or not warnings:
        return envelope

    normalized = dict(envelope)
    meta = dict(normalized.get("meta") or {})
    merged = list(meta.get("warnings") or [])
    for warning in warnings:
        text = str(warning or "").strip()
        if text and text not in merged:
            merged.append(text)
    meta["warnings"] = merged
    normalized["meta"] = meta
    return normalized


def _validate_public_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    _, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    if not unknown_fields:
        return None

    return _unexpected_action_fields_error(
        action=action,
        unexpected=unknown_fields,
        public_fields=public_fields,
        params=params,
    )


def _validate_required_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"][action]
    missing = [field for field in action_spec["required_fields"] if _is_missing(params.get(field))]
    if not missing:
        return None
    field = missing[0]
    reason = _field_missing_reason(params, field)
    if reason == "missing":
        message = f"Action '{action}' is missing required field(s): {', '.join(missing)}."
    else:
        message = f"Action '{action}' requires non-empty field(s): {', '.join(missing)}."
    return validation_error_payload(
        message=message,
        detail={
            "field": field,
            "action": action,
            "missing_fields": missing if reason == "missing" else [],
            "empty_fields": missing if reason != "missing" else [],
            "reason": reason,
            "required_fields": list(action_spec["required_fields"]),
        },
    )


def _build_dispatch_params(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    action_spec = _DISCOVERY_SCHEMA_CONTRACT["action_specs"][action]
    allowed_fields = action_spec["allowed_fields"]
    public_fields = action_spec["public_fields"]
    _, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    unexpected = sorted(
        key
        for key in params.keys()
        if key not in allowed_fields and key not in _TRACE_FIELDS and _has_meaningful_value(params.get(key))
    )
    unexpected = [key for key in unexpected if key in unknown_fields]
    if unexpected:
        return None, _unexpected_action_fields_error(
            action=action,
            unexpected=unexpected,
            public_fields=public_fields,
            params=params,
        )

    required_error = _validate_required_action_fields(params=params, action=action)
    if required_error is not None:
        return None, required_error

    forwarded = {
        key: value
        for key, value in params.items()
        if key in allowed_fields and key not in {"action", "options"}
    }
    for trace_field in _TRACE_FIELDS:
        if trace_field in params:
            forwarded[trace_field] = params[trace_field]
    return forwarded, None


def _validate_action_semantics(
    *,
    action: str,
    forwarded: dict[str, Any],
) -> dict[str, Any] | None:
    if "background" in forwarded and not isinstance(forwarded.get("background"), bool):
        return validation_error_payload(
            message=f"Action '{action}' requires background to be a boolean.",
            detail={
                "field": "background",
                "action": action,
                "provided": forwarded.get("background"),
                "expected_type": "boolean",
            },
            hint="Use background=true for explicit detachment or omit it/false for foreground execution.",
        )

    if action in {"content", "regex"}:
        output_mode = _coerce_output_mode(
            forwarded.get("output_mode"),
            default="matches",
        )
        if not output_mode:
            return validation_error_payload(
                message="output_mode must be one of: matches, files, count.",
                detail={
                    "field": "output_mode",
                    "action": action,
                    "provided": forwarded.get("output_mode"),
                    "allowed_values": sorted(DISCOVERY_OUTPUT_MODES),
                },
            )
        forwarded["output_mode"] = output_mode

    if action in {"list", "names", "content", "regex", "tree"} and "max_depth" in forwarded:
        try:
            max_depth = int(forwarded.get("max_depth"))
        except Exception:
            return validation_error_payload(
                message=f"Action '{action}' requires max_depth to be an integer between 1 and 10.",
                detail={
                    "field": "max_depth",
                    "action": action,
                    "provided": forwarded.get("max_depth"),
                    "expected_type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                },
                hint="Use max_depth=1..10.",
            )
        if max_depth < 1 or max_depth > 10:
            return _integer_range_error(
                action=action,
                field="max_depth",
                provided=forwarded.get("max_depth"),
                minimum=1,
                maximum=10,
            )
        forwarded["max_depth"] = max_depth

    return None


def _resolve_strategy(*, action: str, params: dict[str, Any]) -> tuple[str, list[str]]:
    if action == "roots":
        return "list_allowed_directories", ["list_allowed_directories"]
    if action == "job_status":
        return "async_job_status", ["discovery_async_job"]
    if action == "list":
        return "list_directory", ["list_directory"]
    if action == "names":
        return "glob", ["glob"]
    if action == "content":
        return "grep", ["grep"]
    if action == "regex":
        return "grep", ["grep"]
    if action == "tree":
        return "directory_tree", ["directory_tree"]
    output_mode = _coerce_output_mode(params.get("output_mode"), default="files")
    has_name = not _is_missing(params.get("name_pattern"))
    has_content = not _is_missing(params.get("content_pattern"))
    if output_mode == "matches":
        if has_name and has_content:
            return "grep", ["grep"]
        if has_name:
            return "glob", ["glob"]
        if has_content:
            return "grep", ["grep"]
    return "search_files", ["search_files"]


def _build_discovery_summary(
    *,
    action: str | None,
    success: bool,
    data: Any,
    strategy: str | None,
) -> str | None:
    if not success or not isinstance(data, dict) or not action:
        return None

    if data.get("reason") == "max_output_chars_exceeded":
        original_summary = data.get("original_summary")
        if isinstance(original_summary, dict):
            path = _preferred_discovery_scope_label(original_summary)
            target = path or "the selected scope"
            preview_count = int(data.get("preview_items_count") or 0)
            previewable_count = data.get("total_previewable_items")
            if data.get("preview_items_field") == "tree.children":
                if previewable_count is None:
                    previewable_count = preview_count + int(data.get("omitted_preview_items") or 0)
                descendant_count = data.get("total_descendant_items")
                if descendant_count is None:
                    descendant_count = int(original_summary.get("total_files") or 0) + int(original_summary.get("total_directories") or 0)
                return (
                    f"Result exceeded max_output_chars; compact tree preview returned "
                    f"{preview_count} of {int(previewable_count or 0)} top-level item(s) under {target}"
                    f" ({int(descendant_count or 0)} total descendants scanned)"
                )
            count = previewable_count
            if count is None:
                count = (
                    original_summary.get("returned_count")
                    or original_summary.get("match_count")
                    or original_summary.get("total_count")
                    or original_summary.get("file_count")
                    or original_summary.get("count")
                    or original_summary.get("total_found")
                    or preview_count
                    or 0
                )
            return (
                f"Result exceeded max_output_chars; compact structured preview returned "
                f"{preview_count} preview item(s) for {count} result item(s) under {target}"
            )
        return "Result exceeded max_output_chars; compact preview returned"

    path = _preferred_discovery_scope_label(data)
    if action == "tree" and not path:
        tree = data.get("tree") if isinstance(data.get("tree"), dict) else {}
        path = _safe_path_label(tree.get("path"))
    target = path or "the selected scope"

    if action == "roots":
        count = int(data.get("count") or len(data.get("directories") or []))
        return f"Found {count} allowed root directories"
    if action == "job_status":
        status = str(data.get("status") or "unknown")
        job_id = _safe_path_label(data.get("job_id")) or "unknown job"
        return f"Discovery background job {job_id} is {status}"
    if action == "list":
        returned = int(data.get("returned_count") or len(data.get("items") or []))
        total = int(data.get("total_count") or returned)
        if returned == 0 and data.get("absence_proven") is False:
            return f"Filtered listing returned 0 visible entries under {target}; physical absence is not proven"
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        next_cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
        if total > returned or bool(pagination.get("has_more")):
            suffix = f"; next_cursor={next_cursor}" if next_cursor is not None else ""
            return f"Listed {returned} of {total} entries under {target}{suffix}"
        return f"Listed {returned} entries under {target}"
    incomplete = bool(data.get("truncated")) or data.get("truncation_reason") == "timeout"
    reason = data.get("truncation_reason")
    suffix = f" (incomplete: {reason})" if incomplete and reason else (" (incomplete)" if incomplete else "")

    async_job = data.get("async_job") if isinstance(data.get("async_job"), dict) else None
    poll_guidance = None
    if isinstance(async_job, dict):
        job_id = _safe_path_label(async_job.get("job_id"))
        poll = async_job.get("poll")
        poll_action = str((poll or {}).get("action") or "job_status") if isinstance(poll, dict) else "job_status"
        if job_id:
            poll_guidance = f" Poll with discovery(action='{poll_action}', job_id='{job_id}')."

    def incomplete_zero_summary(label: str, *, operation: str = "scan") -> str | None:
        if not incomplete:
            return None
        reason_note = f"; reason: {reason}" if reason else ""
        return (
            f"Partial {operation}: 0 {label} returned under {target}; "
            f"result is not exhaustive and is not proof of absence "
            f"(coverage unknown{reason_note})."
            f"{poll_guidance or ''}"
        )

    if action == "names":
        count = int(data.get("count") or len(data.get("matches") or []))
        if count == 0:
            zero_summary = incomplete_zero_summary("matching names")
            if zero_summary:
                return zero_summary
        verb = "Partial" if incomplete else "Found"
        return f"{verb} {count} matching names under {target}{suffix}"
    if action == "content":
        output_mode = str(data.get("output_mode") or "matches")
        if output_mode == "files":
            count = int(data.get("file_count") or len(data.get("files") or []))
            if count == 0:
                zero_summary = incomplete_zero_summary("files by content")
                if zero_summary:
                    return zero_summary
            verb = "Partially matched" if incomplete else "Matched"
            return f"{verb} {count} files by content under {target}{suffix}"
        if output_mode == "count":
            count = int(data.get("match_count") or 0)
            if count == 0:
                zero_summary = incomplete_zero_summary("content matches", operation="count")
                if zero_summary:
                    return zero_summary
            verb = "Partially counted" if incomplete else "Counted"
            return f"{verb} {count} content matches under {target}{suffix}"
        count = int(data.get("match_count") or len(data.get("matches") or []))
        if count == 0:
            zero_summary = incomplete_zero_summary("content matches")
            if zero_summary:
                return zero_summary
        verb = "Partial" if incomplete else "Found"
        return f"{verb} {count} content matches under {target}{suffix}"
    if action == "regex":
        output_mode = str(data.get("output_mode") or "matches")
        if output_mode == "files":
            count = int(data.get("file_count") or len(data.get("files") or []))
            if count == 0:
                zero_summary = incomplete_zero_summary("files by regex")
                if zero_summary:
                    return zero_summary
            verb = "Partially matched" if incomplete else "Matched"
            return f"{verb} {count} files by regex under {target}{suffix}"
        if output_mode == "count":
            count = int(data.get("match_count") or 0)
            if count == 0:
                zero_summary = incomplete_zero_summary("regex matches", operation="count")
                if zero_summary:
                    return zero_summary
            verb = "Partially counted" if incomplete else "Counted"
            return f"{verb} {count} regex matches under {target}{suffix}"
        count = int(data.get("match_count") or len(data.get("matches") or []))
        if count == 0:
            zero_summary = incomplete_zero_summary("regex matches")
            if zero_summary:
                return zero_summary
        verb = "Partial" if incomplete else "Found"
        return f"{verb} {count} regex matches under {target}{suffix}"
    if action == "tree":
        tree = data.get("tree") if isinstance(data.get("tree"), dict) else {}
        root_type = str(tree.get("type") or "directory") if isinstance(tree, dict) else "directory"
        root_path = _safe_path_label(tree.get("path")) if isinstance(tree, dict) else None
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        if root_type == "file":
            return f"Mapped file item for {root_path or target}"
        total_files = stats.get("total_files")
        total_directories = stats.get("total_directories")
        if data.get("absence_proven") is False:
            visible_child_directories = max(0, int(total_directories or 0) - 1)
            return (
                f"Mapped filtered directory tree for {target} "
                f"({int(total_files or 0)} visible files, {visible_child_directories} visible child directories); "
                "physical absence is not proven"
            )
        if total_files is not None or total_directories is not None:
            return (
                f"Mapped directory tree for {target} "
                f"({int(total_files or 0)} files, {int(total_directories or 0)} directories)"
            )
        return f"Mapped directory tree for {target}"
    return None


_DISCOVERY_ACTION_HINTS: dict[str, str] = {
    "roots": "Use action='roots' to discover absolute base paths allowed by the current environment ACL.",
    "list": "Use action=list with path to browse entries. Add recursive=true only when you need a broader directory listing.",
    "names": "Use action=names with name_pattern like '*.py' or 'src/**/*.ts' to narrow candidate file names.",
    "content": "Use action=content with content_pattern for literal text discovery; add name_pattern only when filename prefiltering is needed, then use file_ops.read for precise inspection.",
    "regex": "Use action=regex with pattern for ripgrep-style regular expression content search. Use action=content when the text should be treated literally.",
    "tree": "Use action=tree with path and optional max_depth to map structure before exact reads.",
}


def _mark_discovery_pagination_contract(envelope: dict[str, Any], *, action: str | None) -> dict[str, Any]:
    if action != "list" or not isinstance(envelope, dict) or envelope.get("success") is not True:
        return envelope
    data = envelope.get("data")
    if not isinstance(data, dict):
        return envelope
    pagination = data.get("pagination")
    if not isinstance(pagination, dict):
        return envelope

    has_more = bool(pagination.get("has_more"))
    normalized = dict(envelope)
    normalized_data = dict(data)
    normalized_pagination = dict(pagination)
    normalized_pagination["page_limited"] = has_more
    normalized_pagination["result_exhaustive"] = not has_more and not bool(data.get("truncated"))
    normalized_data["pagination"] = normalized_pagination
    normalized_data["page_limited"] = has_more
    normalized_data["result_exhaustive"] = normalized_pagination["result_exhaustive"]
    normalized["data"] = normalized_data
    return normalized


def _default_excludes_zero_warning(*, broad_excludes_active: bool, hidden_excludes_active: bool) -> str:
    if broad_excludes_active and hidden_excludes_active:
        active_policy = "default generated/dependency and hidden-path excludes"
        retry = "include_all=true and include_hidden=true together (both exclusion layers are active)"
    elif broad_excludes_active:
        active_policy = "default generated/dependency excludes"
        retry = "include_all=true"
    else:
        active_policy = "hidden-path excludes"
        retry = "include_hidden=true"
    return (
        f"No entries were returned with Discovery's {active_policy} enabled. "
        "This filtered result does not prove the explicit path is physically empty; "
        f"retry with {retry} when excluded locations are relevant."
    )


def _mark_default_excludes_zero_result_contract(
    envelope: dict[str, Any],
    *,
    action: str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Mark filtered list/names/tree zero results as inconclusive about physical absence."""
    if action not in {"list", "names", "tree"} or not isinstance(envelope, dict) or envelope.get("success") is not True:
        return envelope

    include_all = bool(params.get("include_all", False))
    include_hidden = bool(params.get("include_hidden", False))
    broad_excludes_active = not include_all and (action in {"names", "tree"} or bool(params.get("recursive", False)))
    # list_directory owns hidden filtering separately from exclude_patterns. For
    # non-recursive list, an empty visible page can be caused by hidden entries,
    # but it is not the broad/quarantine failure mode this contract addresses.
    hidden_excludes_active = not include_hidden and (action in {"names", "tree"} or bool(params.get("recursive", False)))
    if not broad_excludes_active and not hidden_excludes_active:
        return envelope

    data = envelope.get("data")
    if not isinstance(data, dict) or bool(data.get("truncated")):
        return envelope

    if action == "list":
        if "total_count" not in data and "items" not in data:
            return envelope
        zero_result = int(data.get("total_count") or len(data.get("items") or [])) == 0
    elif action == "names":
        if "count" not in data and "matches" not in data:
            return envelope
        zero_result = int(data.get("count") or len(data.get("matches") or [])) == 0
    else:
        tree = data.get("tree") if isinstance(data.get("tree"), dict) else {}
        if str(tree.get("type") or "directory") == "file":
            return envelope
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        if "total_files" not in stats or "total_directories" not in stats:
            return envelope
        zero_result = (
            int(stats.get("total_files") or 0) == 0
            and int(stats.get("total_directories") or 0) <= 1
            and not list(tree.get("children") or [])
        )

    if not zero_result:
        return envelope

    normalized = dict(envelope)
    normalized_data = dict(data)
    normalized_data["absence_proven"] = False
    # Supply one sufficient retry, not an ambiguous choice between independent
    # filters. A hidden generated root needs both flags; either alone stays empty.
    normalized_data["retry_options"] = {
        **({"include_all": True} if broad_excludes_active else {}),
        **({"include_hidden": True} if hidden_excludes_active else {}),
    }
    if broad_excludes_active and hidden_excludes_active:
        normalized_data["next_action"] = "retry_with_include_all_and_include_hidden"
    elif broad_excludes_active:
        normalized_data["next_action"] = "retry_with_include_all"
    else:
        normalized_data["next_action"] = "retry_with_include_hidden"
    normalized["data"] = normalized_data
    return _merge_discovery_meta_warnings(
        normalized,
        [
            _default_excludes_zero_warning(
                broad_excludes_active=broad_excludes_active,
                hidden_excludes_active=hidden_excludes_active,
            )
        ],
    )


def _build_discovery_hint(*, action: str | None, envelope: dict[str, Any]) -> str | None:
    if not isinstance(envelope, dict) or envelope.get("success") is True:
        return None

    explicit_hint = envelope.get("hint")
    if isinstance(explicit_hint, str) and explicit_hint.strip():
        return explicit_hint.strip()

    error_obj = envelope.get("error")
    if isinstance(error_obj, dict):
        for key in ("hint", "retry_guidance", "remediation"):
            value = error_obj.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        detail = error_obj.get("detail")
        if isinstance(detail, dict):
            retry_guidance = detail.get("retry_guidance")
            if isinstance(retry_guidance, str) and retry_guidance.strip():
                return retry_guidance.strip()

    if action and action in _DISCOVERY_ACTION_HINTS:
        return _DISCOVERY_ACTION_HINTS[action]
    return None


def _annotate_discovery_envelope(
    envelope: dict[str, Any],
    *,
    action: str | None,
    strategy: str | None,
    executed_tools: list[str] | None,
) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        return envelope

    annotated = _mark_discovery_pagination_contract(dict(envelope), action=action)
    annotated["action"] = action
    annotated["strategy"] = strategy
    annotated["executed_tools"] = list(executed_tools or [])
    annotated["summary"] = _build_discovery_summary(
        action=action,
        success=bool(annotated.get("success")),
        data=annotated.get("data"),
        strategy=strategy,
    )
    hint = _build_discovery_hint(action=action, envelope=annotated)
    if hint is not None:
        annotated["hint"] = hint
    else:
        annotated.pop("hint", None)
    return _canonicalize_discovery_failure(annotated)


def _discovery_async_job_path(job_id: str) -> Path:
    safe_job_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(job_id or ""))
    return _DISCOVERY_ASYNC_JOB_DIR / f"{safe_job_id}.json"


def _is_json_serializable(value: Any) -> bool:
    try:
        safe_json_dumps(value, ensure_ascii=False)
    except Exception:
        return False
    return True


def _public_async_job_snapshot(job: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in job.items()
        if key not in {"task", "context"} and _is_json_serializable(value)
    }


def _persist_async_job_snapshot(job_id: str) -> None:
    job = _DISCOVERY_ASYNC_JOBS.get(job_id)
    if not isinstance(job, dict):
        return
    try:
        _DISCOVERY_ASYNC_JOB_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = _discovery_async_job_path(job_id).with_suffix(".tmp")
        tmp_path.write_text(
            safe_json_dumps(_public_async_job_snapshot(job), ensure_ascii=False),
            encoding="utf-8",
        )
        tmp_path.replace(_discovery_async_job_path(job_id))
    except Exception:
        # Async job persistence is a recovery aid; in-memory status remains the
        # primary owner for same-runtime polling.
        return


def _load_persisted_async_job(job_id: str) -> dict[str, Any] | None:
    try:
        path = _discovery_async_job_path(job_id)
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _is_timeout_zero_match_partial(*, action: str | None, data: Any) -> bool:
    if action not in {"content", "regex"} or not isinstance(data, dict):
        return False
    if not bool(data.get("truncated")):
        return False
    if data.get("truncation_reason") != "timeout":
        return False
    output_mode = str(data.get("output_mode") or "matches")
    if output_mode == "files":
        return int(data.get("file_count") or len(data.get("files") or [])) == 0
    return int(data.get("match_count") or len(data.get("matches") or [])) == 0


def _mark_partial_search_contract(envelope: dict[str, Any], *, action: str | None) -> dict[str, Any]:
    if not isinstance(envelope, dict) or envelope.get("success") is not True:
        return envelope
    data = envelope.get("data")
    if not isinstance(data, dict) or not bool(data.get("truncated")):
        return envelope
    normalized = dict(envelope)
    normalized_data = dict(data)
    normalized_data.setdefault("result_exhaustive", False)
    if _is_timeout_zero_match_partial(action=action, data=normalized_data):
        normalized_data["absence_proven"] = False
        normalized_data["next_action"] = "narrow_search_scope_or_retry_with_larger_time_budget"
        normalized_data["partial_reason"] = "timeout_before_exhaustive_scan"
    normalized["data"] = normalized_data
    return normalized


def _start_async_search_job(
    *,
    action: str,
    runtime_params: dict[str, Any],
    context: dict[str, Any] | None,
    reason: str = "foreground_timeout_partial_zero_match",
    preserve_request_semantics: bool = False,
) -> dict[str, Any]:
    job_id = f"discovery_{uuid4().hex}"
    job_params = dict(runtime_params)
    job_params.pop("background", None)
    if not preserve_request_semantics:
        job_params.pop("cursor", None)
        job_params["search_preset"] = "deep"
        job_params["profile"] = "deep"
        job_params["time_budget_ms"] = max(
            int(job_params.get("time_budget_ms") or 0),
            _DISCOVERY_ASYNC_JOB_TIME_BUDGET_MS,
        )
        job_params["max_results"] = max(
            int(job_params.get("max_results") or 0),
            _DISCOVERY_ASYNC_JOB_MAX_RESULTS,
        )
        job_params["view"] = "full"
    wake_context = _build_discovery_task_wake_context(context)
    _evict_stale_async_jobs()
    _cleanup_persisted_async_jobs()
    _DISCOVERY_ASYNC_JOBS[job_id] = {
        "job_id": job_id,
        "tool_task_id": job_id,
        "tool_name": "discovery",
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "status": "running",
        "action": action,
        "created_at": time.time(),
        "process_id": os.getpid(),
        "params": {key: value for key, value in job_params.items() if key not in _TRACE_FIELDS},
        "context": wake_context,
        "reason": reason,
    }
    _persist_async_job_snapshot(job_id)

    async def _emit_terminal_notification() -> None:
        job = _DISCOVERY_ASYNC_JOBS.get(job_id)
        if not isinstance(job, dict):
            return
        snapshot = _compact_async_status_payload(_public_async_job_snapshot(job), include_result=False)
        snapshot["job_id"] = job_id
        snapshot["tool_task_id"] = job_id
        snapshot["tool_name"] = "discovery"
        snapshot["action"] = action
        snapshot["contract_version"] = TOOL_BACKGROUND_TASK_CONTRACT_VERSION
        snapshot["terminal_journal_event"] = TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE
        snapshot["terminal_result_delivery"] = TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY
        try:
            notification = await emit_tool_background_task_terminal_notification(
                task_snapshot=snapshot,
                tool_context=wake_context,
            )
        except Exception as error:  # pragma: no cover - terminal wake is best-effort at tool boundary
            job["terminal_notification_error"] = {
                "message": str(error) or error.__class__.__name__,
                "type": error.__class__.__name__,
            }
        else:
            job["terminal_notification"] = notification
        finally:
            _persist_async_job_snapshot(job_id)

    async def _runner() -> None:
        try:
            queue_started_at = time.perf_counter()
            async with _DISCOVERY_BACKGROUND_IO_LIMITER:
                queue_wait_ms = max(0, int((time.perf_counter() - queue_started_at) * 1000))
                job = _DISCOVERY_ASYNC_JOBS.get(job_id)
                if isinstance(job, dict):
                    job["background_io_budget"] = {
                        "concurrency_limit": _DISCOVERY_BACKGROUND_IO_CONCURRENCY,
                        "queue_wait_ms": queue_wait_ms,
                    }
                    _persist_async_job_snapshot(job_id)
                result = await _discovery_public(job_params, context)
        except Exception as error:  # pragma: no cover - defensive background boundary
            _DISCOVERY_ASYNC_JOBS[job_id].update({
                "status": "failed",
                "error": {
                    "message": str(error) or error.__class__.__name__,
                    "type": error.__class__.__name__,
                },
                "completed_at": time.time(),
            })
            _persist_async_job_snapshot(job_id)
            await _emit_terminal_notification()
            return
        _DISCOVERY_ASYNC_JOBS[job_id].update({
            "status": "completed" if bool(result.get("success")) else "failed",
            "result": result,
            "completed_at": time.time(),
        })
        _persist_async_job_snapshot(job_id)
        await _emit_terminal_notification()

    task = asyncio.create_task(_runner())
    _DISCOVERY_ASYNC_JOBS[job_id]["task"] = task
    return {
        "job_id": job_id,
        "tool_task_id": job_id,
        "status": "running",
        "poll": {"action": "job_status", "job_id": job_id},
        "reason": reason,
    }

def _compact_async_status_result(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {"available": False}

    summary: dict[str, Any] = {
        "available": True,
        "success": result.get("success"),
    }
    for key in ("action", "summary"):
        if result.get(key) is not None:
            summary[key] = result.get(key)

    meta = result.get("meta")
    if isinstance(meta, dict):
        meta_summary = {
            key: meta.get(key)
            for key in ("truncated", "warnings", "limits")
            if meta.get(key) not in (None, "", [], {})
        }
        if meta_summary:
            summary["meta"] = meta_summary

    data = result.get("data")
    if isinstance(data, dict):
        data_summary: dict[str, Any] = {}
        for key in (
            "reason",
            "preview_strategy",
            "original_summary",
            "preview_items_field",
            "preview_items_count",
            "omitted_items",
            "truncated",
            "truncation_reason",
            "result_exhaustive",
            "absence_proven",
            "partial_reason",
            "next_action",
            "scan_scope",
            "path",
            "output_mode",
            "match_count",
            "file_count",
            "count",
            "total_count",
            "returned_count",
            "pagination",
        ):
            value = data.get(key)
            if value not in (None, "", [], {}):
                data_summary[key] = value
        stats = data.get("stats")
        if isinstance(stats, dict):
            for target_key, source_key in (
                ("file_count", "total_files"),
                ("directory_count", "total_directories"),
                ("total_size_bytes", "total_size"),
            ):
                value = stats.get(source_key)
                if value not in (None, "", [], {}) and target_key not in data_summary:
                    data_summary[target_key] = value
        if data_summary:
            summary["data"] = data_summary
    return summary


def _async_status_result_exhaustive(result: Any) -> bool | None:
    if not isinstance(result, dict) or result.get("success") is not True:
        return None
    data = result.get("data")
    if not isinstance(data, dict):
        return None
    explicit = data.get("result_exhaustive")
    if isinstance(explicit, bool):
        return explicit
    if bool(data.get("truncated")):
        return False
    pagination = data.get("pagination")
    if isinstance(pagination, dict) and bool(pagination.get("has_more")):
        return False
    return True


def _compact_async_status_payload(payload: dict[str, Any], *, include_result: bool = False) -> dict[str, Any]:
    compact = dict(payload)
    result = compact.get("result")
    if include_result:
        return compact
    if "result" in compact:
        compact.pop("result", None)
        compact["result_summary"] = _compact_async_status_result(result)
        result_exhaustive = _async_status_result_exhaustive(result)
        if result_exhaustive is not None:
            compact["result_exhaustive"] = result_exhaustive
    return compact


def _build_status_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    params = {"job_id": forwarded.get("job_id")}
    if forwarded.get("view") is not None:
        params["view"] = forwarded.get("view")
    return params


async def _route_status(*, forwarded: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    del context
    job_id = str(forwarded.get("job_id") or "").strip()
    if not job_id:
        return validation_error_payload(
            message="Action 'job_status' requires job_id.",
            detail={"field": "job_id", "action": "job_status"},
        )
    job = _DISCOVERY_ASYNC_JOBS.get(job_id)
    if job is None:
        job = _load_persisted_async_job(job_id)
    if job is None:
        return validation_error_payload(
            message=f"Discovery async job not found: {job_id}.",
            detail={"field": "job_id", "action": "job_status", "job_id": job_id},
            hint="Check the job_id returned by the partial discovery result.",
        )
    payload = _public_async_job_snapshot(job)
    if (
        payload.get("status") == "running"
        and job_id not in _DISCOVERY_ASYNC_JOBS
        and payload.get("process_id") != os.getpid()
    ):
        payload["status"] = "detached"
        payload["result_exhaustive"] = False
        payload["next_action"] = "narrow_search_scope_or_retry_with_larger_time_budget"
        payload["warning"] = "Async job was created in another runtime process; live task ownership is unavailable in this process."

    for key in _DISCOVERY_STATUS_RUNTIME_KEYS:
        payload.pop(key, None)

    include_result = str(forwarded.get("view") or "").strip().lower() == "full"
    if not include_result:
        return _compact_async_status_payload(payload)

    max_output_chars = _coerce_optional_positive_int(forwarded.get("max_output_chars"))
    if max_output_chars is not None and "result" in payload:
        try:
            result_exceeds_cap = len(safe_json_dumps(payload, ensure_ascii=False)) > max_output_chars
        except Exception:
            result_exceeds_cap = True
        if result_exceeds_cap:
            compact = _compact_async_status_payload(payload)
            compact["truncated"] = True
            compact["result_omitted"] = True
            return compact
    return payload


def _build_roots_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    params = {}
    if forwarded.get("max_output_chars") is not None:
        params["max_output_chars"] = forwarded.get("max_output_chars")
    return params


def _build_list_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    params = {
        "path": forwarded.get("path", "."),
        "recursive": bool(forwarded.get("recursive", False)),
        "include_hidden": bool(forwarded.get("include_hidden", False)),
    }
    if forwarded.get("max_depth") is not None:
        params["max_depth"] = forwarded.get("max_depth")
    if bool(forwarded.get("recursive", False)):
        params = _apply_discovery_exclude_policy(params, forwarded=forwarded)
    # Always page public listings, including cursor-only continuation requests.
    # Keep the primitive scan guard independent so totals/has_more remain honest.
    params["limit"] = _coerce_optional_positive_int(forwarded.get("max_results")) or 200
    if forwarded.get("cursor") is not None:
        params["offset"] = forwarded.get("cursor")
    if forwarded.get("time_budget_ms") is not None:
        params["time_budget_ms"] = forwarded.get("time_budget_ms")
    if forwarded.get("profile") is not None:
        params["profile"] = forwarded.get("profile")
    return params


def _build_names_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    recursive = forwarded.get("recursive")
    recursive = True if recursive is None else bool(recursive)
    name_pattern = str(forwarded.get("name_pattern") or "*").strip() or "*"
    params = {
        "path": forwarded.get("path", "."),
        "pattern": _normalize_recursive_name_pattern(name_pattern) if recursive else name_pattern.replace("\\", "/"),
        "recursive": recursive,
        "include_details": False,
    }
    max_results = _coerce_optional_positive_int(forwarded.get("max_results"))
    if max_results is not None:
        params["max_results"] = max_results
    if forwarded.get("cursor") is not None:
        params["cursor"] = forwarded.get("cursor")
    if forwarded.get("max_depth") is not None:
        params["max_depth"] = forwarded.get("max_depth")
    if forwarded.get("time_budget_ms") is not None:
        params["time_budget_ms"] = forwarded.get("time_budget_ms")
    if forwarded.get("search_preset") is not None:
        params["search_preset"] = forwarded.get("search_preset")
    # Discovery owns the bounded names-search contract. The primitive guard still
    # blocks unbounded drive/filesystem-root scans, while a recursive name query
    # with explicit finite depth, time, and result caps is admitted.
    if (
        recursive
        and _has_meaningful_value(forwarded.get("name_pattern"))
        and forwarded.get("max_depth") is not None
        and forwarded.get("time_budget_ms") is not None
        and max_results is not None
    ):
        params["allow_root_search"] = True
    return _apply_discovery_exclude_policy(params, forwarded=forwarded)


_GREP_MATCH_OUTPUT_CONTROLS = ("context_lines", "before_context", "after_context", "only_matching")


def _build_grep_params(forwarded: dict[str, Any], *, pattern: str, fixed_string: bool) -> dict[str, Any]:
    """Shared content/regex projection onto the grep primitive."""
    output_mode = _coerce_output_mode(forwarded.get("output_mode"), default="matches") or "matches"
    params: dict[str, Any] = {
        "path": forwarded.get("path", "."),
        "pattern": pattern,
        "recursive": True,
        "output_mode": output_mode,
    }
    if fixed_string:
        params["fixed_string"] = True
    if output_mode == "matches":
        for key in _GREP_MATCH_OUTPUT_CONTROLS:
            if forwarded.get(key) is not None:
                params[key] = forwarded.get(key)
    max_results = _coerce_optional_positive_int(forwarded.get("max_results"))
    if max_results is not None:
        params["max_results"] = max_results
    for key in ("cursor", "time_budget_ms", "search_preset", "case_sensitive", "max_depth", "multiline"):
        if forwarded.get(key) is not None:
            params[key] = forwarded.get(key)
    for key in ("file_types", "name_pattern"):
        if not _is_missing(forwarded.get(key)):
            params[key] = forwarded.get(key)
    return _apply_discovery_exclude_policy(params, forwarded=forwarded)


def _build_content_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    return _build_grep_params(forwarded, pattern=str(forwarded.get("content_pattern") or ""), fixed_string=True)


def _build_regex_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    return _build_grep_params(forwarded, pattern=str(forwarded.get("pattern") or ""), fixed_string=False)


def _build_tree_params(forwarded: dict[str, Any]) -> dict[str, Any]:
    params = {
        "path": forwarded.get("path", "."),
        "max_depth": forwarded.get("max_depth", 3),
        "include_hidden": bool(forwarded.get("include_hidden", False)),
    }
    params = _apply_discovery_exclude_policy(params, forwarded=forwarded)
    max_results = _coerce_optional_positive_int(forwarded.get("max_results"))
    if max_results is not None:
        params["max_results"] = max_results
    if forwarded.get("time_budget_ms") is not None:
        params["time_budget_ms"] = forwarded.get("time_budget_ms")
    if forwarded.get("profile") is not None:
        params["profile"] = forwarded.get("profile")
    return params


def _workspace_index_pattern_variants(pattern: str) -> tuple[str, ...]:
    values: list[str] = []
    current = str(pattern or "*").replace("\\", "/").strip() or "*"
    while current:
        if current not in values:
            values.append(current)
        if not current.startswith("**/"):
            break
        current = current[3:]
    return tuple(values or ["*"])


def _workspace_index_path_matches(entry: Any, patterns: tuple[str, ...]) -> bool:
    relative_path = str(entry.relative_path).replace("\\", "/")
    pure_path = PurePosixPath(relative_path)
    for raw_pattern in patterns:
        for pattern in _workspace_index_pattern_variants(raw_pattern):
            if "/" not in pattern:
                if fnmatch.fnmatch(str(entry.name), pattern):
                    return True
                continue
            if pure_path.match(pattern) or fnmatch.fnmatch(relative_path, pattern):
                return True
    return False


async def _query_workspace_index(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
    patterns: tuple[str, ...],
    entry_types: tuple[str, ...],
    limit: int,
    offset: int = 0,
    apply_broad_excludes: bool = True,
    sort_key: Callable[[Any], Any] | None = None,
    validate_file_metadata: bool = True,
    preserve_root_quarantine: bool = True,
    short_circuit_limit: bool = False,
) -> tuple[Any, Any] | None:
    file_service, root = await _resolve_index_query_root(
        forwarded=forwarded,
        context=context,
    )
    if root is None:
        return None
    try:
        policy_root = await resolve_search_policy_root(
            file_service,
            search_path=root,
            requested_path=str(forwarded.get("path", ".")),
            context=context,
        )
        if policy_root is None:
            policy_root = root
        include_all = bool(forwarded.get("include_all", False)) or not apply_broad_excludes
        exclude_patterns = normalize_exclude_patterns(
            include_all,
            forwarded.get("exclude_patterns"),
        )
        if not bool(forwarded.get("include_hidden", False)):
            for hidden_pattern in _DISCOVERY_HIDDEN_EXCLUDE_PATTERNS:
                if hidden_pattern not in exclude_patterns:
                    exclude_patterns.append(hidden_pattern)
        query_exclude_patterns = workspace_index_query_exclude_patterns(
            exclude_patterns,
            preserve_root_quarantine=preserve_root_quarantine,
        )
        query_exclude_matcher = build_exclude_matcher(query_exclude_patterns, policy_root)
        build_exclude_patterns = workspace_index_exclude_patterns(exclude_patterns)
        structural_exclude_matcher = build_exclude_matcher(build_exclude_patterns, policy_root)
        policy_fingerprint = build_workspace_index_policy_fingerprint(
            exclude_patterns=build_exclude_patterns,
            root_quarantine_patterns=getattr(build_exclude_patterns, "root_quarantine_patterns", ()),
            policy_root=policy_root,
        )
        entry_type_set = frozenset(entry_types)
        result = await get_workspace_index_service().query(
            file_service=file_service,
            root=root,
            policy_fingerprint=policy_fingerprint,
            exclude_predicate=structural_exclude_matcher.matches,
            entry_predicate=lambda entry: (
                entry.entry_type in entry_type_set
                and _workspace_index_path_matches(entry, patterns)
                and not query_exclude_matcher.matches_relative(
                    str(entry.relative_path),
                    name=str(entry.name),
                )
            ),
            recursive=bool(forwarded.get("recursive", True)),
            max_depth=forwarded.get("max_depth"),
            include_hidden=bool(forwarded.get("include_hidden", False)),
            include_files="file" in entry_type_set,
            include_directories="directory" in entry_type_set,
            validate_file_metadata=bool(validate_file_metadata),
            sort_key=sort_key,
            short_circuit_limit=bool(short_circuit_limit),
            offset=max(0, int(offset)),
            limit=max(1, int(limit)),
            query_budget_ms=max(1, int(forwarded.get("time_budget_ms") or 1500)),
            trigger_build=False,
        )
    except Exception:
        return None
    if not result.usable:
        return None
    return file_service, result


async def _route_indexed_names(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any] | None:
    recursive = True if forwarded.get("recursive") is None else bool(forwarded.get("recursive"))
    query_forwarded = dict(forwarded)
    query_forwarded["recursive"] = recursive
    page_size = _coerce_optional_positive_int(forwarded.get("max_results")) or 100
    offset = max(0, int(forwarded.get("cursor") or 0))
    pattern = str(forwarded.get("name_pattern") or "*").strip() or "*"
    async with search_admission(op_name="discovery:names") as search_lease:
        indexed = await _query_workspace_index(
            forwarded=query_forwarded,
            context=context,
            patterns=(pattern,),
            entry_types=("file",),
            limit=page_size,
            offset=offset,
            short_circuit_limit=True,
        )
    if indexed is None:
        return None
    _file_service, result = indexed
    matches = [entry.path for entry in result.entries]
    next_cursor = offset + len(matches) if result.truncated and matches else None
    payload = {
        "matches": matches,
        "count": len(matches),
        "pattern": pattern,
        "sort_by": "path",
        "base_path": str(result.snapshot.requested_root),
        "total_matches_seen": int(result.total_matches),
        "truncated": bool(result.truncated),
        "scan_scope": str(result.snapshot.requested_root),
        "used_nodes": int(result.snapshot.entry_count),
        "queue_wait_ms": int(search_lease.queue_wait_ms),
        "pagination": {
            "cursor": offset,
            "page_size": page_size,
            "next_cursor": next_cursor,
            "has_more": bool(result.truncated),
            "scan_limit": offset + page_size,
        },
        "result_exhaustive": not result.truncated,
        "index": _index_diagnostics(result, live_verified=True),
    }
    if result.truncated:
        payload["truncation_reason"] = "page_size_limit"
    return attach_contract_meta(
        payload,
        truncated=bool(result.truncated),
        limits={"max_results": page_size, "page_size": page_size, "scan_limit": offset + page_size},
        warnings=[],
    )


def _workspace_index_list_guard(forwarded: dict[str, Any], *, page_size: int, offset: int) -> Any:
    expected_results = max(200, offset + page_size)
    defaults = {
        "max_nodes": max(3000, expected_results * 10),
        "max_total_bytes": 8 * 1024 * 1024,
        "time_budget_ms": 1800,
        "max_results": max(1500, expected_results * 4),
    }
    params = _build_list_params(forwarded)
    params.pop("limit", None)
    params.pop("offset", None)
    return build_limit_guard(params, tool_name="list_directory", defaults=defaults)


def _workspace_index_list_item(entry: Any) -> dict[str, Any]:
    item = {
        "name": str(entry.relative_path),
        "type": str(entry.entry_type),
        "modified": datetime.fromtimestamp(int(entry.mtime_ns) / 1_000_000_000).isoformat(),
    }
    if entry.entry_type == "file":
        size = int(entry.size)
        item["size"] = size
        item["size_bytes_on_disk"] = size
        item["size_bytes_normalized_utf8"] = size
    return item


async def _route_indexed_list(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not bool(forwarded.get("recursive", False)):
        return None
    page_size = _coerce_optional_positive_int(forwarded.get("max_results")) or 200
    offset = max(0, int(forwarded.get("cursor") or 0))
    guard = _workspace_index_list_guard(forwarded, page_size=page_size, offset=offset)
    collection_limit = max(1, min(int(guard.max_nodes), int(guard.max_results)))
    indexed = await _query_workspace_index(
        forwarded=forwarded,
        context=context,
        patterns=("*",),
        entry_types=("file", "directory"),
        limit=collection_limit,
        offset=0,
        apply_broad_excludes=True,
        sort_key=lambda entry: (int(entry.depth), str(entry.relative_path)),
        preserve_root_quarantine=False,
        short_circuit_limit=True,
    )
    if indexed is None:
        return None
    _file_service, result = indexed

    collected: list[tuple[Any, dict[str, Any]]] = []
    file_count = 0
    directory_count = 0
    total_size = 0
    for entry in result.entries:
        if not guard.try_consume(add_nodes=1):
            break
        item = _workspace_index_list_item(entry)
        if not guard.try_consume(add_results=1, add_bytes=len(str(item).encode("utf-8", errors="ignore"))):
            break
        collected.append((entry, item))
        if entry.entry_type == "file":
            file_count += 1
            total_size += int(entry.size)
        else:
            directory_count += 1
    if result.truncated and not guard.truncated:
        guard.mark_truncated(f"max_results exceeded ({guard.max_results}). Partial result returned.")

    ordered = sorted(
        collected,
        key=lambda pair: (0 if pair[0].entry_type == "directory" else 1, str(pair[0].relative_path)),
    )
    total_count = len(ordered)
    page = [item for _entry, item in ordered[offset : offset + page_size]]
    has_more = offset + page_size < total_count
    pagination = {
        "offset": offset,
        "limit": page_size,
        "has_more": has_more,
        "page": (offset // page_size) + 1,
        "total_pages": max(1, (total_count + page_size - 1) // page_size),
    }
    if has_more:
        pagination["next_cursor"] = offset + len(page)
    if offset > 0:
        pagination["previous_cursor"] = max(0, offset - page_size)
    if guard.truncated:
        pagination["listing_may_be_incomplete"] = True

    payload = {
        "path": str(result.snapshot.requested_root),
        "items": page,
        "total_count": total_count,
        "returned_count": len(page),
        "file_count": file_count,
        "directory_count": directory_count,
        "total_size": total_size,
        "total_size_bytes_on_disk": total_size,
        "truncated": bool(guard.truncated),
        "result_exhaustive": not guard.truncated and not has_more,
        "index": _index_diagnostics(result, live_verified=True),
        "pagination": pagination,
    }
    return attach_contract_meta_with_guard(
        payload,
        guard=guard,
        warnings=list(guard.warnings),
        include_guard_warnings=False,
    )


def _build_index_tree(
    entries: list[Any],
    *,
    root_path: str,
    max_depth: int,
    guard: Any,
) -> tuple[dict[str, Any], dict[str, int]]:
    root_name = Path(root_path).name or root_path
    root: dict[str, Any] = {
        "name": root_name,
        "type": "directory",
        "path": root_path,
        "size": 0,
        "children": [],
    }
    stats = {"total_files": 0, "total_directories": 0, "total_size": 0}
    if not guard.try_consume(add_nodes=1, add_results=1):
        return root, stats
    stats["total_directories"] = 1
    nodes: dict[str, dict[str, Any]] = {"": root}
    for entry in entries:
        if entry.depth > max_depth:
            continue
        if not guard.try_consume(add_nodes=1, add_results=1):
            continue
        parts = PurePosixPath(entry.relative_path).parts
        parent_key = "/".join(parts[:-1])
        node = {
            "name": entry.name,
            "type": entry.entry_type,
            "path": entry.path,
            "size": int(entry.size),
        }
        if entry.entry_type == "directory":
            node["children"] = []
            stats["total_directories"] += 1
        else:
            stats["total_files"] += 1
            stats["total_size"] += int(entry.size)
            if not guard.try_consume(add_bytes=max(0, int(entry.size))):
                continue
        parent = nodes.get(parent_key)
        if parent is None:
            continue
        parent.setdefault("children", []).append(node)
        if entry.entry_type == "directory":
            nodes[entry.relative_path] = node
    return root, stats


async def _route_indexed_tree(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any] | None:
    max_depth = max(1, int(forwarded.get("max_depth") or 3))
    guard = build_limit_guard(_build_tree_params(forwarded), tool_name="directory_tree")
    entry_limit = max(1, min(int(guard.max_nodes), int(guard.max_results)) - 1)
    indexed = await _query_workspace_index(
        forwarded={**forwarded, "recursive": True, "max_depth": max_depth},
        context=context,
        patterns=("*",),
        entry_types=("file", "directory"),
        limit=entry_limit,
        offset=0,
        sort_key=lambda entry: tuple(PurePosixPath(str(entry.relative_path)).parts),
        preserve_root_quarantine=False,
        short_circuit_limit=True,
    )
    if indexed is None:
        return None
    _file_service, result = indexed
    tree, stats = _build_index_tree(
        list(result.entries),
        root_path=str(result.snapshot.requested_root),
        max_depth=max_depth,
        guard=guard,
    )
    if result.truncated:
        guard.mark_truncated(f"max_results exceeded ({guard.max_results}). Partial result returned.")
    payload = {
        "tree": tree,
        "stats": stats,
        "truncated": bool(guard.truncated),
        "result_exhaustive": not guard.truncated,
        "index": _index_diagnostics(result, live_verified=True),
    }
    return attach_contract_meta_with_guard(
        payload,
        guard=guard,
        warnings=list(guard.warnings),
        include_guard_warnings=False,
    )


async def _route_name_filtered_content(
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    raw_result = await _GREP_HANDLER(_build_content_params(forwarded), context)
    if _is_raw_filesystem_failure(raw_result):
        return _raw_failure_for_outer_normalizer(raw_result)

    payload, contract_meta = _split_payload_meta(raw_result)
    payload["name_pattern"] = forwarded.get("name_pattern")
    payload["content_pattern"] = forwarded.get("content_pattern")
    payload["match_type"] = "filename_content_intersection"
    return attach_contract_meta(
        payload,
        truncated=bool(contract_meta.get("truncated") or payload.get("truncated")),
        limits=contract_meta.get("limits"),
        warnings=list(contract_meta.get("warnings") or []),
        trace_id=contract_meta.get("trace_id"),
    )


async def _narrow_root_scope_candidates(
    *,
    path: Any,
    context: dict[str, Any] | None,
    limit: int = 8,
) -> list[str]:
    """Return concrete first-level directory scopes for a blocked root search."""
    try:
        raw = await _LIST_DIRECTORY_HANDLER(
            {
                "path": str(path or "."),
                "recursive": False,
                "include_hidden": False,
                "limit": max(1, min(20, int(limit))),
            },
            context,
        )
    except Exception:
        return []
    if _is_raw_filesystem_failure(raw):
        return []
    payload, _meta = _split_payload_meta(raw)
    candidates: list[str] = []
    root_label = _safe_path_label(path)
    for item in list(payload.get("items") or []):
        if not isinstance(item, dict) or str(item.get("type") or "").lower() != "directory":
            continue
        name = _safe_path_label(item.get("name"))
        if name and name.startswith(("$", "%")):
            continue
        candidate = _safe_path_label(item.get("path"))
        if not candidate and root_label and name:
            candidate = str(Path(root_label) / name)
        if candidate and candidate not in candidates:
            candidates.append(candidate)
        if len(candidates) >= limit:
            break
    return candidates


async def _enrich_discovery_scope_failure(
    raw_result: dict[str, Any],
    *,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    if not _is_raw_filesystem_failure(raw_result):
        return raw_result
    if str(raw_result.get("error_code") or "") != "FS_SCOPE_TOO_BROAD":
        return raw_result

    candidates = await _narrow_root_scope_candidates(
        path=forwarded.get("path", "."),
        context=context,
    )
    enriched = dict(raw_result)
    detail = dict(enriched.get("detail") or {})
    detail.update(
        {
            "browsable": True,
            "searchable": True,
            "requested_search_admitted": False,
            "search_admission": "bounded_names_only",
            "bounded_root_search_shape": {
                "action": "names",
                "required": list(_DISCOVERY_ROOT_SEARCH_ADMISSION["required"]),
            },
        }
    )
    if candidates:
        detail["recommended_paths"] = candidates
        example_path = candidates[0]
        enriched["error"] = (
            f"Root path {forwarded.get('path')} is browsable, but this search shape is not admitted. "
            f"Retry under a concrete subdirectory such as {example_path}."
        )
        enriched["remediation"] = f"Retry with path={example_path!r}, or supply every bounded names-search guardrail."
    else:
        enriched["error"] = (
            f"Root path {forwarded.get('path')} is browsable, but this search shape is not admitted. "
            "Retry under a concrete first-level subdirectory or supply every bounded names-search guardrail."
        )
        enriched["remediation"] = (
            "Use discovery(action='list', path=<root>) to choose a first-level directory, then retry there; "
            "bounded names search requires name_pattern, finite max_depth, max_results, and time_budget_ms."
        )
    enriched["detail"] = detail
    enriched["next_action"] = "retry_with_recommended_path_or_complete_bounded_names_shape"
    return enriched


async def _dispatch_discovery_action(
    *,
    action: str,
    forwarded: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    if action == "roots":
        return await _LIST_ALLOWED_DIRECTORIES_HANDLER(_build_roots_params(forwarded), context)
    if action == "job_status":
        return await _route_status(forwarded=forwarded, context=context)
    if action in {"index", "relations"}:
        service = get_workspace_index_service()
        arguments = {"file_service": FileService.from_context(context), "root": forwarded["path"]}
        if forwarded.get("time_budget_ms") is not None:
            arguments["time_budget_ms"] = forwarded["time_budget_ms"]
        # The repo RAG scope is the ``user`` axis, so both lifecycle and query
        # need the caller's identity: the vector layer stores it as a mandatory
        # metadata filter. Absent identity is not an error here — it just means
        # no vector arm, which is the pre-existing behaviour.
        user_id = (context or {}).get("user_id")
        if user_id:
            arguments["user_id"] = user_id
        try:
            if action == "index":
                return await service.project_index(**arguments, operation=forwarded["operation"])
            return await service.project_relations(
                **arguments, symbol=forwarded["symbol"], limit=forwarded.get("max_results") or 12,
            )
        except ValueError as error:
            return validation_error_payload(message=str(error), detail={"action": action})
    if action == "list":
        indexed_result = (
            await _route_indexed_list(forwarded=forwarded, context=context)
            if _discovery_primitive_handlers_are_default()
            else None
        )
        if indexed_result is not None:
            return indexed_result
        return await _LIST_DIRECTORY_HANDLER(_build_list_params(forwarded), context)
    if action == "names":
        indexed_result = (
            await _route_indexed_names(forwarded=forwarded, context=context)
            if _discovery_primitive_handlers_are_default()
            else None
        )
        if indexed_result is not None:
            return indexed_result
        raw_result = await _GLOB_HANDLER(_build_names_params(forwarded), context)
        return await _enrich_discovery_scope_failure(
            raw_result,
            forwarded=forwarded,
            context=context,
        )
    if action == "content":
        if not _is_missing(forwarded.get("name_pattern")):
            return await _route_name_filtered_content(forwarded=forwarded, context=context)
        return await _GREP_HANDLER(_build_content_params(forwarded), context)
    if action == "regex":
        return await _GREP_HANDLER(_build_regex_params(forwarded), context)
    if action == "tree":
        indexed_result = (
            await _route_indexed_tree(forwarded=forwarded, context=context)
            if _discovery_primitive_handlers_are_default()
            else None
        )
        if indexed_result is not None:
            return indexed_result
        return await _TREE_HANDLER(_build_tree_params(forwarded), context)


def _unsupported_discovery_action_hint(raw_action: Any) -> str:
    if isinstance(raw_action, str) and raw_action.strip().lower() == "status":
        return (
            "For filesystem path metadata use file_ops(action='stat', path='<path>'). "
            "For a discovery background-job handle use discovery(action='job_status', job_id='<job_id>')."
        )
    return "Use file_ops.read for file contents; discovery is for locating files, names, matches, trees, roots, and background-job inspection."


@filesystem_public_handler(
    default_view=DISCOVERY_DEFAULT_VIEW,
    normalize_params=False,
    schema_aliases=("discovery",),
    allowed_params=_DISCOVERY_DECORATOR_ALLOWED_PARAMS,
)
async def _discovery_public(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    raw_action = params.get("action")
    if not isinstance(raw_action, str) or not raw_action.strip():
        return validation_error_payload(
            message="discovery requires a non-empty action.",
            detail={
                "field": "action",
                "expected": list(DISCOVERY_VISIBLE_ACTIONS),
            },
            hint="Example: discovery(action='names', path='.', name_pattern='*.py')",
        )

    action = raw_action.strip().lower()
    if action not in DISCOVERY_VISIBLE_ACTIONS:
        return validation_error_payload(
            message=f"Unsupported discovery action: {raw_action}.",
            detail={
                "field": "action",
                "provided": raw_action,
                "allowed_actions": list(DISCOVERY_VISIBLE_ACTIONS),
            },
            hint=_unsupported_discovery_action_hint(raw_action),
        )

    forwarded, error = _build_dispatch_params(
        params=params,
        action=action,
    )
    if error is not None:
        return error
    assert forwarded is not None

    semantic_error = _validate_action_semantics(action=action, forwarded=forwarded)
    if semantic_error is not None:
        return semantic_error

    return await _dispatch_discovery_action(
        action=action,
        forwarded=forwarded,
        context=context,
    )


async def discovery(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Validate the discovery action grammar, then route through the shared filesystem contract."""
    started_at = start_timer()
    raw_params, context = resolve_handler_invocation(*args, **kwargs)
    response_view = _resolve_public_response_view(raw_params)
    trace_id = extract_trace_id(raw_params, context)
    discovery_warnings: list[str] = []

    raw_action = raw_params.get("action")
    action = str(raw_action or "").strip().lower() if isinstance(raw_action, str) else None
    strategy, executed_tools = _resolve_strategy(
        action=action or "",
        params=raw_params,
    ) if action in DISCOVERY_VISIBLE_ACTIONS else (None, [])

    if not action:
        return _finalize_public_discovery_result(_annotate_discovery_envelope(
            validation_error_envelope(
                started_at=started_at,
                trace_id=trace_id,
                message="discovery requires a non-empty action.",
                detail={
                    "field": "action",
                    "expected": list(DISCOVERY_VISIBLE_ACTIONS),
                },
                hint="Example: discovery(action='names', path='.', name_pattern='*.py')",
            ),
            action=action,
            strategy=strategy,
            executed_tools=executed_tools,
        ), response_view=response_view)

    if action not in DISCOVERY_VISIBLE_ACTIONS:
        return _finalize_public_discovery_result(_annotate_discovery_envelope(
            validation_error_envelope(
                started_at=started_at,
                trace_id=trace_id,
                message=f"Unsupported discovery action: {raw_action}.",
                detail={
                    "field": "action",
                    "provided": raw_action,
                    "allowed_actions": list(DISCOVERY_VISIBLE_ACTIONS),
                },
                hint=_unsupported_discovery_action_hint(raw_action),
            ),
            action=action,
            strategy=strategy,
            executed_tools=executed_tools,
        ), response_view=response_view)

    canonical_params, option_repair_warnings = _canonicalize_flat_discovery_options(raw_params)
    discovery_warnings.extend(option_repair_warnings)
    canonical_params, misbound_option_warnings = _canonicalize_misbound_discovery_action_options(
        params=canonical_params,
        action=action,
    )
    discovery_warnings.extend(misbound_option_warnings)
    canonical_params, action_alias_warnings = _canonicalize_discovery_action_aliases(
        params=canonical_params,
        action=action,
    )
    discovery_warnings.extend(action_alias_warnings)
    action_alias = None
    if action == "list" and _has_meaningful_value(canonical_params.get("name_pattern")):
        action_alias = "names"
    if action_alias is not None:
        canonical_params = dict(canonical_params)
        canonical_params["action"] = action_alias
        action = action_alias
        strategy, executed_tools = _resolve_strategy(
            action=action,
            params=canonical_params,
        )

    raw_validation_error = _validate_legacy_root_config_fields(
        params=canonical_params,
        action=action,
    ) or _validate_canonical_options(
        params=canonical_params,
        action=action,
    )
    if raw_validation_error is not None:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(raw_validation_error.get("error") or "discovery validation failed"),
                    detail=dict(raw_validation_error.get("detail") or {}),
                    hint=str(raw_validation_error.get("hint") or "") or None,
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)

    validated_params, ownership_error = _validate_action_field_ownership(
        params=canonical_params,
        action=action,
    )
    if ownership_error is not None:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(ownership_error.get("error") or "discovery validation failed"),
                    detail=dict(ownership_error.get("detail") or {}),
                    hint=str(ownership_error.get("hint") or "") or None,
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)
    assert validated_params is not None

    raw_validation_error = _validate_required_action_fields(
        params=validated_params,
        action=action,
    )
    if raw_validation_error is not None:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(raw_validation_error.get("error") or "discovery validation failed"),
                    detail=dict(raw_validation_error.get("detail") or {}),
                    hint=str(raw_validation_error.get("hint") or "") or None,
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)

    raw_validation_error = _validate_public_action_fields(
        params=validated_params,
        action=action,
    )
    if raw_validation_error is not None:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(raw_validation_error.get("error") or "discovery validation failed"),
                    detail=dict(raw_validation_error.get("detail") or {}),
                    hint=str(raw_validation_error.get("hint") or "") or None,
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)

    try:
        prepared_params = normalize_common_params(validated_params)
        prepared_params = _flatten_discovery_search_options(prepared_params)
    except ValueError as error:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(error),
                    detail={
                        "field": "params",
                        "action": action,
                    },
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)

    semantic_error = _validate_action_semantics(
        action=action,
        forwarded={key: value for key, value in prepared_params.items() if key != "options"},
    )
    if semantic_error is not None:
        return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
            _annotate_discovery_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(semantic_error.get("error") or "discovery validation failed"),
                    detail=dict(semantic_error.get("detail") or {}),
                    hint=str(semantic_error.get("hint") or "") or None,
                ),
                action=action,
                strategy=strategy,
                executed_tools=executed_tools,
            ),
            discovery_warnings,
        ), response_view=response_view)

    strategy, executed_tools = _resolve_strategy(
        action=action,
        params=prepared_params,
    )
    runtime_params = _promote_discovery_output_controls_for_decorator(prepared_params)

    if _is_explicit_background_requested(action=action, params=prepared_params):
        job_start = _start_async_search_job(
            action=action,
            runtime_params=runtime_params,
            context=context,
            reason="explicit_background_requested",
            preserve_request_semantics=True,
        )
        return _build_discovery_background_start_ack(action=action, job_start=job_start)

    foreground_params = dict(runtime_params)
    foreground_params.pop("background", None)
    raw_envelope = await _discovery_public(foreground_params, context)
    raw_envelope = _normalize_discovery_exclude_policy_warnings(
        raw_envelope,
        params=prepared_params,
    )
    raw_envelope = _mark_default_excludes_zero_result_contract(
        raw_envelope,
        action=action,
        params=prepared_params,
    )
    raw_envelope = _mark_partial_search_contract(raw_envelope, action=action)
    return _finalize_public_discovery_result(_merge_discovery_meta_warnings(
        _annotate_discovery_envelope(
            raw_envelope,
            action=action,
            strategy=strategy,
            executed_tools=executed_tools,
        ),
        discovery_warnings,
    ), response_view=response_view)


__all__ = ["discovery"]
