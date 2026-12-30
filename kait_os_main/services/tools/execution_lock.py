"""Global tool execution lock helpers.

병렬/연속 호출에서 동일 계열 mutating 액션이 경합할 때
비결정적 실패가 발생하지 않도록 런타임 전역 락을 제공한다.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.observability import resolve_latency_threshold_ms
from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock
from kait_os_main.tools.execution_lock_policy import (
    ToolExecutionLockSpec,
    _SERIAL_EXECUTION_MODE_MUTATING,
    _normalize_scalar,
    _resolve_action,
    _resolve_serial_execution_mode,
    build_fallback_execution_lock_spec,
    is_mutating_tool_action,
    is_mutating_tool_invocation,
    resolve_tool_execution_lock_spec,
)

logger = logging.getLogger(__name__)

# This is the shared global tool-execution lock (the reference implementation
# other lock/limiter call sites in the codebase should mirror) -- its own warn
# threshold should not be the one hardcoded exception to the env-override rule.
_LOCK_WAIT_WARN_THRESHOLD_ENV = "KAIT_TOOL_EXECUTION_LOCK_WARN_MS"


def _lock_wait_warn_threshold_ms() -> float:
    return resolve_latency_threshold_ms(_LOCK_WAIT_WARN_THRESHOLD_ENV, 50.0)


@dataclass
class _LockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    owner_task_id: int | None = None
    depth: int = 0
    ref_count: int = 0


_LOCK_TABLE: dict[str, _LockEntry] = {}
_LOCK_TABLE_GUARD = asyncio.Lock()

def should_require_db_serialization(
    *,
    manual: dict[str, Any] | None,
    tool_args: dict[str, Any] | None = None,
) -> bool:
    """Centralize db-session serialization decision for parallel tool execution."""
    if not RuntimeExecutorConfig.ENABLE_PARALLEL_TOOLS:
        return True

    if not isinstance(manual, dict):
        return False

    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    if bool(metadata.get("force_db_lock")):
        return True

    serial_requested = bool(metadata.get("serial_execution") or metadata.get("mutates_state"))
    if not serial_requested:
        return False

    serial_mode = _resolve_serial_execution_mode(metadata)
    if serial_mode == _SERIAL_EXECUTION_MODE_MUTATING:
        action = _resolve_action(tool_args)
        if not action:
            return True
        return is_mutating_tool_invocation(
            manual=manual,
            args=tool_args,
            tool_name=str(manual.get("name") or "") if isinstance(manual, dict) else None,
        )

    return True


async def _acquire_entry(key: str) -> tuple[_LockEntry, int, bool]:
    current_task = asyncio.current_task()
    task_id = id(current_task) if current_task is not None else -1

    async with _LOCK_TABLE_GUARD:
        entry = _LOCK_TABLE.get(key)
        if entry is None:
            entry = _LockEntry()
            _LOCK_TABLE[key] = entry
        entry.ref_count += 1

        if entry.owner_task_id == task_id:
            entry.depth += 1
            return entry, task_id, True

    return entry, task_id, False


def _is_entry_idle(entry: _LockEntry) -> bool:
    return entry.ref_count == 0 and entry.owner_task_id is None and not entry.lock.locked()


async def _prune_entry_if_idle(key: str) -> None:
    async with _LOCK_TABLE_GUARD:
        entry = _LOCK_TABLE.get(key)
        if entry is None:
            return
        if _is_entry_idle(entry):
            _LOCK_TABLE.pop(key, None)


async def _release_entry_ref(*, key: str, task_id: int) -> None:
    release_underlying = False
    entry: _LockEntry | None = None
    remove_key = False

    async with _LOCK_TABLE_GUARD:
        entry = _LOCK_TABLE.get(key)
        if entry is None:
            return

        if entry.owner_task_id == task_id and entry.depth > 0:
            entry.depth -= 1
            if entry.depth == 0:
                entry.owner_task_id = None
                if entry.lock.locked():
                    release_underlying = True

        if entry.ref_count > 0:
            entry.ref_count -= 1

        remove_key = _is_entry_idle(entry)
        if remove_key:
            _LOCK_TABLE.pop(key, None)

    if release_underlying and entry is not None:
        try:
            entry.lock.release()
        except RuntimeError:
            logger.debug("[ToolExecutionLock] lock release skipped (already released): %s", key)
        await _prune_entry_if_idle(key)


@asynccontextmanager
async def acquire_distributed_tool_execution_lock(
    *,
    key: str,
    db_session: Any,
    timeout_ms: int | None = None,
) -> Any:
    async with acquire_distributed_lock(
        key=key,
        db_session=db_session,
        timeout_ms=timeout_ms,
    ):
        yield


@asynccontextmanager
async def acquire_tool_execution_lock(
    *,
    key: str,
    timeout_ms: int | None = None,
) -> Any:
    """Acquire re-entrant process-global lock for tool execution scope."""
    normalized_key = _normalize_scalar(key, max_len=512)
    if not normalized_key:
        yield
        return

    entry, task_id, reentrant = await _acquire_entry(normalized_key)
    if reentrant:
        try:
            yield
        finally:
            await _release_entry_ref(key=normalized_key, task_id=task_id)
        return

    try:
        if timeout_ms and timeout_ms > 0:
            await asyncio.wait_for(entry.lock.acquire(), timeout=float(timeout_ms) / 1000.0)
        else:
            await entry.lock.acquire()
    except asyncio.TimeoutError as exc:
        await _release_entry_ref(key=normalized_key, task_id=task_id)
        raise TimeoutError(f"Tool execution lock timeout: {normalized_key}") from exc
    except (asyncio.CancelledError, Exception):
        # CancelledError is a BaseException: cancelled waiters still own a
        # reference even though they never entered the protected operation.
        await _release_entry_ref(key=normalized_key, task_id=task_id)
        raise

    async with _LOCK_TABLE_GUARD:
        latest = _LOCK_TABLE.get(normalized_key)
        if latest is not None:
            latest.owner_task_id = task_id
            latest.depth = max(1, latest.depth)

    try:
        yield
    finally:
        await _release_entry_ref(key=normalized_key, task_id=task_id)


@asynccontextmanager
async def acquire_tool_execution_guard(
    *,
    key: str,
    timeout_ms: int | None = None,
    db_session: Any = None,
    distributed: bool = True,
) -> Any:
    local_wait_started = time.perf_counter()
    async with acquire_tool_execution_lock(key=key, timeout_ms=timeout_ms):
        local_wait_ms = int((time.perf_counter() - local_wait_started) * 1000)
        if local_wait_ms >= _lock_wait_warn_threshold_ms():
            logger.warning(
                "[ToolExecutionLock] local lock wait=%sms key=%s timeout_ms=%s",
                local_wait_ms,
                key,
                timeout_ms,
            )

        if distributed:
            distributed_wait_started = time.perf_counter()
            async with acquire_distributed_tool_execution_lock(
                key=key,
                db_session=db_session,
                timeout_ms=timeout_ms,
            ):
                distributed_wait_ms = int((time.perf_counter() - distributed_wait_started) * 1000)
                if distributed_wait_ms >= _lock_wait_warn_threshold_ms():
                    logger.warning(
                        "[ToolExecutionLock] distributed lock wait=%sms key=%s timeout_ms=%s",
                        distributed_wait_ms,
                        key,
                        timeout_ms,
                    )
                yield
            return
        yield


__all__ = [
    "build_fallback_execution_lock_spec",
    "should_require_db_serialization",
    "is_mutating_tool_action",
    "ToolExecutionLockSpec",
    "acquire_distributed_tool_execution_lock",
    "acquire_tool_execution_guard",
    "acquire_tool_execution_lock",
    "resolve_tool_execution_lock_spec",
]
