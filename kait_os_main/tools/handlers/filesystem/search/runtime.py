"""Filesystem search runtime helpers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import time
from typing import Any

from anyio import CapacityLimiter

from kait_os_main.core.common.observability import resolve_latency_threshold_ms
from kait_os_main.core.filesystem import FileService
from kait_os_main.core.runtime.mounts import runtime_mounts_from_context
from kait_os_main.utils.text_truncation import truncate_text_middle

from ..core.access import resolve_accessible_path
from ..core.errors import FS_SCOPE_TOO_BROAD
from .common import is_root_search_blocked, is_rg_available, to_int

logger = logging.getLogger(__name__)
_CURSOR_MAX = 10_000_000

# Process-wide fan-out cap for rg-backed search calls (grep/search_files and discovery search actions).
# rg itself is I/O-bound (a subprocess), not CPU-bound, so this is deliberately
# generous by default; override per-deployment via env rather than editing code.
_SEARCH_CONCURRENCY_ENV = "KAIT_FS_SEARCH_CONCURRENCY"
_DEFAULT_SEARCH_CONCURRENCY = 4
_SEARCH_QUEUE_WAIT_WARNING_ENV = "KAIT_FS_SEARCH_QUEUE_WAIT_WARNING_MS"
_DEFAULT_SEARCH_QUEUE_WAIT_WARNING_MS = 1000.0


def _resolve_search_concurrency_limit() -> int:
    raw = os.getenv(_SEARCH_CONCURRENCY_ENV, "")
    limit = to_int(raw, _DEFAULT_SEARCH_CONCURRENCY, minimum=1)
    return limit if limit > 0 else _DEFAULT_SEARCH_CONCURRENCY


SEARCH_CONCURRENCY_LIMITER = CapacityLimiter(_resolve_search_concurrency_limit())


_DIRECT_SEARCH_ADMISSION_TOOL_NAMES = frozenset({"glob", "glob_files", "grep", "search_files"})
_DISCOVERY_SEARCH_ACTIONS = frozenset({"names", "content", "regex"})


@dataclass(slots=True)
class _SearchAdmissionLease:
    op_name: str
    queue_wait_seconds: float
    queue_wait_ms: int
    owner_task: asyncio.Task[Any] | None
    queue_wait_warning_emitted: bool = False


_SEARCH_ADMISSION_LEASE: ContextVar[_SearchAdmissionLease | None] = ContextVar(
    "filesystem_search_admission_lease",
    default=None,
)


def requires_search_admission(*, lookup_name: str, tool_args: dict[str, Any] | None = None) -> bool:
    """Return whether common tool dispatch must reserve shared search capacity."""

    normalized_name = str(lookup_name or "").strip().lower()
    if normalized_name in _DIRECT_SEARCH_ADMISSION_TOOL_NAMES:
        return True
    if normalized_name != "discovery":
        return False
    action = str((tool_args or {}).get("action") or "").strip().lower()
    return action in _DISCOVERY_SEARCH_ACTIONS


def _current_search_admission() -> _SearchAdmissionLease | None:
    lease = _SEARCH_ADMISSION_LEASE.get()
    if lease is None:
        return None
    try:
        current_task = asyncio.current_task()
    except RuntimeError:
        return None
    # ContextVars are copied into child tasks. Only the task that acquired the
    # limiter may reuse the lease; inherited child contexts must acquire their
    # own capacity instead of silently expanding one token into more work.
    return lease if lease.owner_task is current_task else None


@asynccontextmanager
async def search_admission(*, op_name: str) -> AsyncIterator[_SearchAdmissionLease]:
    """Acquire the process-wide search slot once and allow same-task re-entry."""

    active_lease = _current_search_admission()
    if active_lease is not None:
        yield active_lease
        return

    queue_wait_started_at = time.perf_counter()
    async with SEARCH_CONCURRENCY_LIMITER:
        queue_wait_seconds = max(0.0, time.perf_counter() - queue_wait_started_at)
        lease = _SearchAdmissionLease(
            op_name=str(op_name or "search"),
            queue_wait_seconds=queue_wait_seconds,
            queue_wait_ms=max(0, int(queue_wait_seconds * 1000)),
            owner_task=asyncio.current_task(),
        )
        token = _SEARCH_ADMISSION_LEASE.set(lease)
        try:
            yield lease
        finally:
            _SEARCH_ADMISSION_LEASE.reset(token)


def scope_too_broad_error(search_path: Path) -> dict[str, Any]:
    return {
        "error": "Root search is blocked by default. Please narrow path to a workspace/project directory.",
        "error_code": FS_SCOPE_TOO_BROAD,
        "detail": {
            "requested_path": str(search_path),
            "scan_scope": str(search_path),
        },
        "next_action": "narrow_search_scope",
        "remediation": "검색 path를 프로젝트/하위 디렉토리로 좁혀 호출하세요.",
    }


def coerce_cursor(value: Any) -> tuple[int, str | None]:
    if value is None:
        return 0, None
    if isinstance(value, bool):
        return 0, "cursor must be an integer >= 0"
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0, "cursor must be an integer >= 0"
    if parsed < 0:
        return 0, "cursor must be an integer >= 0"
    if parsed > _CURSOR_MAX:
        return 0, f"cursor must be <= {_CURSOR_MAX}"
    return parsed, None


async def resolve_search_scope(
    file_service: FileService,
    *,
    path: str,
    allow_root_search: bool,
    require_dir: bool = False,
) -> tuple[Path | None, dict[str, Any] | None]:
    resolved_path, path_error = await resolve_accessible_path(
        file_service,
        path,
        require_exists=True,
        require_dir=require_dir,
    )
    if path_error:
        return None, path_error
    assert resolved_path is not None

    if is_root_search_blocked(search_path=resolved_path, allow_root_search=allow_root_search):
        return None, scope_too_broad_error(resolved_path)
    return resolved_path, None


def _resolved_candidate_root(raw_root: Any, *, search_path: Path) -> Path | None:
    try:
        candidate = Path(str(raw_root or "")).expanduser().resolve()
        resolved_search = search_path.expanduser().resolve()
        resolved_search.relative_to(candidate)
        return candidate
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


async def resolve_search_policy_root(
    file_service: FileService,
    *,
    search_path: Path,
    requested_path: str,
    context: dict[str, Any] | None = None,
    mount_origin: dict[str, Any] | None = None,
) -> Path | None:
    """Resolve the root that owns default root-only broad-discovery quarantine.

    Logical mount provenance wins. Otherwise choose the most specific active
    runtime mount or allowed root containing the physical search path. Never
    promote an arbitrary unrestricted search_path into policy authority.
    """

    resolved_mount_origin = mount_origin
    if resolved_mount_origin is None:
        resolved_mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")
    if isinstance(resolved_mount_origin, dict):
        mount_payload = resolved_mount_origin.get("mount")
        if isinstance(mount_payload, dict):
            candidate = _resolved_candidate_root(mount_payload.get("physical_path"), search_path=search_path)
            if candidate is not None:
                return candidate

    candidate_roots: list[Path] = []
    for mount in runtime_mounts_from_context(context):
        if not mount.allows("read"):
            continue
        candidate = _resolved_candidate_root(mount.physical_path, search_path=search_path)
        if candidate is not None:
            candidate_roots.append(candidate)

    try:
        allowed_roots = await file_service.allowed_directories()
    except Exception:
        allowed_roots = []
    for raw_root in allowed_roots:
        candidate = _resolved_candidate_root(raw_root, search_path=search_path)
        if candidate is not None:
            candidate_roots.append(candidate)

    if not candidate_roots:
        return None
    return max(candidate_roots, key=lambda candidate: len(candidate.parts))


def summarize_error(error: Exception, *, max_chars: int = 160) -> str:
    text = " ".join(str(error).strip().split()) or error.__class__.__name__
    if len(text) > max_chars:
        return " ".join(truncate_text_middle(text, max_chars=max_chars).split())
    return text


def append_cursor_warnings(*, warnings: list[str], cursor: int, max_results: int) -> None:
    """Append only actionable cursor warnings.

    Normal pagination state belongs in the structured `pagination.cursor` field.
    Echoing `cursor=N` as a warning spends public payload budget and makes a
    healthy second-page request look suspicious.
    """
    if cursor >= max_results:
        warnings.append("cursor exceeds active max_results window; increase max_results or profile.")


def reset_guard_elapsed_for_fallback(guard: Any) -> None:
    """Give the declared Python fallback a real scan budget after rg timeout.

    The guard is created before the rg attempt. If rg consumes the full time
    budget and raises ``TimeoutError``, immediately running the Python fallback
    with the same ``started_at`` makes the fallback stop before scanning any
    node. That violates the explicit fallback contract and returns misleading
    empty results. Reset only the elapsed timer; keep limits/warnings/usage as
    the same request-owned guard metadata.
    """

    try:
        guard.started_at = time.perf_counter()
    except Exception:
        return


def paginate_items(
    items: list[Any],
    *,
    cursor: int,
    page_size: int,
    truncated: bool = False,
) -> tuple[list[Any], int | None]:
    paged_items = items[cursor : cursor + page_size]
    next_cursor: int | None = None
    if paged_items:
        candidate_cursor = cursor + len(paged_items)
        if candidate_cursor < len(items) or truncated:
            next_cursor = candidate_cursor
    return paged_items, next_cursor


def _warn_search_queue_wait(*, op_name: str, queue_wait_ms: int, warnings: list[str]) -> None:
    """Log concurrency-slot queueing without polluting actionable warnings.

    The structured ``queue_wait_ms`` result field preserves this diagnostic for
    callers; public warnings remain reserved for conditions requiring action.
    """

    _ = warnings
    threshold_ms = resolve_latency_threshold_ms(
        _SEARCH_QUEUE_WAIT_WARNING_ENV,
        _DEFAULT_SEARCH_QUEUE_WAIT_WARNING_MS,
    )
    if queue_wait_ms < threshold_ms:
        return
    limit = int(SEARCH_CONCURRENCY_LIMITER.total_tokens)
    logger.warning(
        "[FilesystemSearch] %s waited %sms for a search concurrency slot (limit=%s); "
        "this delay is queueing, not rg execution time.",
        op_name,
        queue_wait_ms,
        limit,
    )



def _attach_queue_wait_ms(result: Any, queue_wait_ms: int) -> Any:
    if isinstance(result, dict):
        merged = dict(result)
        merged["queue_wait_ms"] = queue_wait_ms
        return merged
    return result


def _exclude_queue_wait_from_guard_budget(guard: Any, queue_wait_seconds: float) -> None:
    """Keep shared-limiter queueing out of the request-owned scan budget.

    The guard is created before scope resolution, so shift its start only by the
    measured limiter wait instead of resetting it. This preserves pre-queue
    request work in the budget while preventing capacity pressure from making a
    successful backend result look like a scan timeout.
    """

    if queue_wait_seconds <= 0:
        return
    try:
        guard.started_at = float(guard.started_at) + queue_wait_seconds
    except (AttributeError, TypeError, ValueError):
        return


async def run_with_rg_fallback(
    *,
    op_name: str,
    guard,
    warnings: list[str],
    rg_available: Callable[[], bool] | None = None,
    run_rg: Callable[[], Awaitable[Any]],
    run_python: Callable[[], Awaitable[Any]],
    on_rg_error: Callable[[Exception], dict[str, Any] | None] | None = None,
) -> tuple[Any | None, dict[str, Any] | None]:
    async def _run_under_admission(
        lease: _SearchAdmissionLease,
        *,
        exclude_queue_wait_from_guard: bool,
    ) -> tuple[Any | None, dict[str, Any] | None]:
        queue_wait_seconds = lease.queue_wait_seconds
        queue_wait_ms = lease.queue_wait_ms
        if exclude_queue_wait_from_guard:
            _exclude_queue_wait_from_guard_budget(guard, queue_wait_seconds)
        if not lease.queue_wait_warning_emitted:
            _warn_search_queue_wait(op_name=op_name, queue_wait_ms=queue_wait_ms, warnings=warnings)
            lease.queue_wait_warning_emitted = True

        check_rg = rg_available or is_rg_available
        if check_rg():
            try:
                result = await run_rg()
                return _attach_queue_wait_ms(result, queue_wait_ms), None
            except TimeoutError as rg_timeout:
                warnings.append(f"ripgrep timed out ({guard.time_budget_ms}ms), fallback to python backend.")
                logger.warning("ripgrep %s timed out, falling back to python: %s", op_name, rg_timeout)
                reset_guard_elapsed_for_fallback(guard)
            except Exception as rg_error:
                if on_rg_error is not None:
                    early_response = on_rg_error(rg_error)
                    if early_response is not None:
                        return None, _attach_queue_wait_ms(early_response, queue_wait_ms)
                warnings.append(
                    f"ripgrep failed ({summarize_error(rg_error)}), fallback to python backend.",
                )
                logger.warning("ripgrep %s failed, falling back to python: %s", op_name, rg_error)
        result = await run_python()
        return _attach_queue_wait_ms(result, queue_wait_ms), None

    active_lease = _current_search_admission()
    if active_lease is not None:
        # Common dispatch acquired before the search handler built its guard, so
        # the queue wait is already absent from the scan budget. Preserve it for
        # result diagnostics without shifting the guard a second time.
        return await _run_under_admission(
            active_lease,
            exclude_queue_wait_from_guard=False,
        )

    # Direct handler calls still build the guard before reaching this helper.
    # Keep their historical queue-wait exclusion while sharing the same owner.
    async with search_admission(op_name=op_name) as lease:
        return await _run_under_admission(
            lease,
            exclude_queue_wait_from_guard=True,
        )


__all__ = [
    "append_cursor_warnings",
    "coerce_cursor",
    "paginate_items",
    "reset_guard_elapsed_for_fallback",
    "resolve_search_policy_root",
    "resolve_search_scope",
    "requires_search_admission",
    "run_with_rg_fallback",
    "search_admission",
    "scope_too_broad_error",
    "summarize_error",
]
