"""Hold the Windows system awake only while KAIT has runnable executions.

The OS has no notion of "the backend is working". Its only signal is
``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`` on a live
thread, so an idle-sleep timer fires in the middle of a running turn unless
something holds that state.

This owner holds it conditionally:

* an execution is genuinely in flight (``ACTIVE_EXECUTION_STATUSES`` + the
  canonical runnable predicate + an unexpired lease) -> hold
  ``ES_CONTINUOUS | ES_SYSTEM_REQUIRED``
* nothing is in flight -> clear to ``ES_CONTINUOUS`` so idle sleep behaves
  normally again

It deliberately does *not* request ``ES_DISPLAY_REQUIRED``: the monitor may
still turn off while the backend works.

Scope and limits
----------------
``ES_CONTINUOUS`` is per-thread, so this must run on the thread that stays
alive for the process lifetime (the event-loop thread). The state is released
by the OS when that thread exits, so a crashed backend cannot pin the machine
awake.

This does **not** stop a Windows Update forced restart. That path ignores
execution-state requests and is governed by the update policy, not by this
module.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, or_, select

from kait_os_main.core.common.env_flags import env_float, is_truthy_env_var
from kait_os_main.core.execution.session_continuation_contract import (
    runnable_execution_filter_expression,
)
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES

logger = logging.getLogger(__name__)

ES_SYSTEM_REQUIRED = 0x00000001
ES_CONTINUOUS = 0x80000000

POLL_SECONDS = env_float("KAIT_EXECUTION_WAKE_LOCK_POLL_SECONDS", 5.0, minimum=1.0)


def _enabled() -> bool:
    return is_truthy_env_var("KAIT_EXECUTION_WAKE_LOCK_ENABLED", default="true")


def _set_execution_state(flags: int) -> bool:
    """Apply one execution-state request on the calling thread.

    Returns False on a non-Windows platform or when the call fails, so callers
    can log the loss of the guarantee instead of assuming it holds.
    """

    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        set_state = kernel32.SetThreadExecutionState
        set_state.argtypes = [ctypes.c_uint]
        set_state.restype = ctypes.c_uint
        previous = set_state(flags)
        if previous == 0:
            logger.warning(
                "Execution wake lock call failed (last_error=%s)",
                ctypes.get_last_error(),
            )
            return False
        return True
    except Exception as exc:  # pragma: no cover - platform/driver dependent
        logger.warning("Execution wake lock unavailable (%s)", type(exc).__name__)
        return False


async def count_active_executions() -> int:
    """Count executions that are genuinely in flight.

    A bare status filter is not enough. A worker killed mid-turn leaves its row
    at RUNNING with an expired lease, and nothing renews it. Holding the system
    awake for that row would invert this module's contract: the host could never
    sleep again, which is the exact failure the conditional was meant to avoid.

    So the count uses the canonical status and admission predicates plus the
    lease the recovery owner already treats as the ownership signal:

    * PENDING counts — it is queued and will run, so the host must stay up to
      pick it up.
    * RUNNING counts only while its lease is unexpired. An expired lease means
      no process is working it, and ``services/execution/execution_recovery.py``
      already treats that row as claimable rather than owned.
    """

    from kait_os_main.db_models.database import AsyncSessionLocal

    now_ts = datetime.now(UTC)
    in_flight = or_(
        ExecutionState.status == ExecutionStatus.PENDING,
        and_(
            ExecutionState.status == ExecutionStatus.RUNNING,
            ExecutionState.lease_expires_at.is_not(None),
            ExecutionState.lease_expires_at > now_ts,
        ),
    )

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(func.count())
            .select_from(ExecutionState)
            .where(
                ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
                runnable_execution_filter_expression(),
                in_flight,
            )
        )
        return int(result.scalar_one() or 0)


class ExecutionWakeLock:
    """Conditional system-awake holder driven by active execution count."""

    def __init__(self, *, poll_seconds: float = POLL_SECONDS) -> None:
        self._poll_seconds = poll_seconds
        self._held = False
        self._last_error: str | None = None

    @property
    def held(self) -> bool:
        return self._held

    def status(self) -> dict[str, Any]:
        return {
            "held": self._held,
            "poll_seconds": self._poll_seconds,
            "last_error": self._last_error,
        }

    def _acquire(self) -> None:
        if self._held:
            return
        if _set_execution_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
            self._held = True
            logger.info("Execution wake lock acquired (active execution present)")

    def _release(self) -> None:
        if not self._held:
            return
        if _set_execution_state(ES_CONTINUOUS):
            self._held = False
            logger.info("Execution wake lock released (no active execution)")

    async def reconcile(self) -> None:
        """Apply the state the current execution count requires."""

        active = await count_active_executions()
        if active > 0:
            self._acquire()
        else:
            self._release()

    async def run_observer(self) -> None:
        """Poll execution state for the process lifetime.

        Never raises: a failure to read the database must not take down the
        lifespan, and a stale hold is safer than a lost one.
        """

        if not _enabled():
            logger.info("Execution wake lock disabled by KAIT_EXECUTION_WAKE_LOCK_ENABLED")
            return
        if sys.platform != "win32":
            logger.info("Execution wake lock inactive on platform %s", sys.platform)
            return

        while True:
            try:
                await self.reconcile()
                self._last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                if message != self._last_error:
                    logger.warning("Execution wake lock reconcile failed (%s)", message)
                    self._last_error = message
            await asyncio.sleep(self._poll_seconds)

    def release_now(self) -> None:
        """Release synchronously during shutdown so a clean stop does not pin the host."""

        self._release()
