"""Distributed ownership supervisor for schedule jobs.

`SchedulerService` owns schedule registration and job metadata. This module owns
only the long-running lock-maintenance loop so the service boundary stays
extractable without introducing a second scheduler owner.
"""

from __future__ import annotations

import asyncio
from typing import Any


class ScheduleJobOwnershipSupervisor:
    """Maintain one active owner per schedule job using a distributed lock factory."""

    def __init__(
        self,
        *,
        job_runtime: dict[str, dict[str, Any]],
        lock_factory,
        lock_timeout_ms: int,
        retry_delay_seconds: float,
        logger,
    ) -> None:
        self._job_runtime = job_runtime
        self._lock_factory = lock_factory
        self._lock_timeout_ms = lock_timeout_ms
        self._retry_delay_seconds = retry_delay_seconds
        self._logger = logger

    def start(
        self,
        *,
        job_id: str,
        metadata: dict[str, Any],
        dispatch_wrapper,
        recovery_fire_at,
    ) -> None:
        runtime = self._job_runtime.get(job_id)
        if not isinstance(runtime, dict):
            return
        stop_event = asyncio.Event()
        runtime["ownership_stop_event"] = stop_event
        runtime["dispatch_wrapper"] = dispatch_wrapper
        runtime["recovery_fire_at"] = recovery_fire_at
        runtime["ownership_task"] = asyncio.create_task(
            self._run_loop(job_id=job_id, metadata=metadata),
            name=f"scheduler-ownership:{job_id}",
        )

    def stop(self, job_id: str) -> asyncio.Task[Any] | None:
        runtime = self._job_runtime.get(job_id)
        if not isinstance(runtime, dict):
            return None
        stop_event = runtime.pop("ownership_stop_event", None)
        if isinstance(stop_event, asyncio.Event):
            stop_event.set()
        task = runtime.pop("ownership_task", None)
        runtime.pop("dispatch_wrapper", None)
        runtime.pop("recovery_fire_at", None)
        if isinstance(task, asyncio.Task):
            task.cancel()
            return task
        return None

    async def _run_loop(self, *, job_id: str, metadata: dict[str, Any]) -> None:
        from kait_os_main.db_models.database import engine as db_engine

        while True:
            runtime = self._job_runtime.get(job_id)
            if not isinstance(runtime, dict):
                metadata["active"] = False
                return
            stop_event = runtime.get("ownership_stop_event")
            if not isinstance(stop_event, asyncio.Event):
                metadata["active"] = False
                return
            if stop_event.is_set():
                metadata["active"] = False
                return

            try:
                async with self._lock_factory(
                    key=self._build_key(job_id),
                    engine=db_engine,
                    timeout_ms=self._lock_timeout_ms,
                ):
                    metadata["active"] = True
                    metadata.pop("reason", None)
                    recovery_fire_at = runtime.pop("recovery_fire_at", None)
                    dispatch_wrapper = runtime.get("dispatch_wrapper")
                    if recovery_fire_at is not None and callable(dispatch_wrapper):
                        self._logger.info(
                            "Recovered missed schedule trigger %s at startup/reload (scheduled_at=%s)",
                            job_id,
                            recovery_fire_at.isoformat(),
                        )
                        asyncio.create_task(dispatch_wrapper(suppress_jitter=True))
                    await stop_event.wait()
            except asyncio.CancelledError:
                metadata["active"] = False
                raise
            except TimeoutError:
                metadata["active"] = False
                metadata["reason"] = "awaiting_scheduler_ownership"
                await self._wait_for_retry(stop_event)
            except Exception:
                metadata["active"] = False
                metadata["reason"] = "scheduler_ownership_error"
                self._logger.exception("Failed to maintain scheduler ownership for %s", job_id)
                await self._wait_for_retry(stop_event)
            finally:
                if not stop_event.is_set():
                    metadata["active"] = False
                    metadata.setdefault("reason", "awaiting_scheduler_ownership")

    async def _wait_for_retry(self, stop_event: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self._retry_delay_seconds)
        except asyncio.TimeoutError:
            return

    @staticmethod
    def _build_key(job_id: str) -> str:
        return f"scheduler:job:{job_id}"
