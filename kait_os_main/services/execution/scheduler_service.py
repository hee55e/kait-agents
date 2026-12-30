"""Minimal scheduling service used for trigger registrations."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from kait_os_main.core.common.env_flags import env_float, env_int
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.numeric_utils import coerce_positive_int
from kait_os_main.schemas.cognitive_architecture import TriggerDefinition
from kait_os_main.services.execution.scheduler_runtime_policy import (
    DEFAULT_SCHEDULE_JITTER_FRACTION,
    DEFAULT_SCHEDULE_JITTER_MAX_SECONDS,
    ScheduleRuntimePolicyPoller,
    build_schedule_dispatch_wrapper,
    build_schedule_trigger,
    coerce_non_negative_float,
    coerce_non_negative_int,
    extract_registration_signature,
    is_one_shot_trigger,
    mark_schedule_skip,
    resolve_catch_up_policy,
    resolve_jitter_delay_seconds,
    resolve_missed_one_shot_policy,
    normalize_datetime_utc,
    record_inactive_schedule_registration,
    resolve_cron_recovery_fire_at,
    resolve_interval_schedule_state,
    resolve_schedule_durability,
)
from kait_os_main.services.execution.scheduler_ownership import ScheduleJobOwnershipSupervisor
from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock

logger = logging.getLogger(__name__)

_SCHEDULER_OWNERSHIP_RETRY_TIMEOUT_MS = env_int(
    "KAIT_SCHEDULER_OWNERSHIP_RETRY_TIMEOUT_MS", 1000, minimum=10
)
_SCHEDULER_OWNERSHIP_RETRY_DELAY_SEC = env_float(
    "KAIT_SCHEDULER_OWNERSHIP_RETRY_DELAY_SEC", 0.5, minimum=0.01
)


class SchedulerService:
    """Thin wrapper around APScheduler (when available).

    The implementation gracefully degrades to an in-memory registry when
    APScheduler is not installed so that the rest of the system can be tested
    without the dependency.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._job_runtime: dict[str, dict[str, Any]] = {}
        self._scheduler = None
        self._cron_trigger_cls = None
        self._interval_trigger_cls = None
        self._apscheduler_available = False
        self._apscheduler_error: str | None = None
        self._distributed_ownership_enabled = True
        self._runtime_policy = ScheduleRuntimePolicyPoller(self._jobs)
        self._ownership_supervisor = ScheduleJobOwnershipSupervisor(
            job_runtime=self._job_runtime,
            lock_factory=acquire_distributed_lock,
            lock_timeout_ms=_SCHEDULER_OWNERSHIP_RETRY_TIMEOUT_MS,
            retry_delay_seconds=_SCHEDULER_OWNERSHIP_RETRY_DELAY_SEC,
            logger=logger,
        )

        try:  # pragma: no cover - optional dependency
            from apscheduler.schedulers.asyncio import AsyncIOScheduler
            from apscheduler.triggers.cron import CronTrigger
            from apscheduler.triggers.interval import IntervalTrigger

            self._scheduler = AsyncIOScheduler()
            self._cron_trigger_cls = CronTrigger
            self._interval_trigger_cls = IntervalTrigger
            self._apscheduler_available = True
        except Exception:  # pragma: no cover - dependency missing at runtime
            self._apscheduler_error = "APScheduler not available; schedule triggers will not run"
            logger.warning(self._apscheduler_error)

    @property
    def scheduler_available(self) -> bool:
        return self._apscheduler_available and self._scheduler is not None

    @property
    def scheduler_error(self) -> str | None:
        return self._apscheduler_error

    def start(self) -> None:
        if self.scheduler_available and not self._scheduler.running:  # type: ignore[attr-defined]
            self._scheduler.start()
        self._runtime_policy.start_if_available(scheduler_available=self.scheduler_available)

    async def register_schedule(
        self,
        *,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
        callback,
        last_triggered_at: datetime | None = None,
        distributed_ownership: bool = False,
    ) -> bool:
        """Register a schedule-based trigger."""
        config = trigger.config or {}
        schedule_kind = str(config.get("schedule_kind") or "cron").strip().lower()
        if schedule_kind not in {"cron", "interval"}:
            schedule_kind = "cron"

        cron_expression_raw = config.get("cron")
        cron_expression = cron_expression_raw.strip() if isinstance(cron_expression_raw, str) else ""
        interval_seconds = coerce_positive_int(config.get("interval_seconds"))
        timezone = config.get("timezone")
        timezone_name = timezone.strip() if isinstance(timezone, str) and timezone.strip() else None
        misfire_grace_seconds = coerce_non_negative_int(config.get("misfire_grace_seconds"))
        if misfire_grace_seconds is None:
            misfire_grace_seconds = 300
        coalesce = coerce_bool_value(config.get("coalesce"), default=True)
        max_instances = coerce_positive_int(config.get("max_instances"))
        if max_instances is None:
            # 기본은 단일 실행으로 유지해 overlap 연쇄(무한 catch-up)를 차단한다.
            max_instances = 1

        catch_up_policy = resolve_catch_up_policy(config)
        missed_one_shot_policy = resolve_missed_one_shot_policy(config)
        durability = resolve_schedule_durability(config)
        jitter_enabled = coerce_bool_value(config.get("jitter_enabled"), default=True)
        jitter_fraction = coerce_non_negative_float(
            config.get("jitter_fraction"),
            default=DEFAULT_SCHEDULE_JITTER_FRACTION,
        )
        jitter_max_seconds = coerce_non_negative_int(config.get("jitter_max_seconds"))
        if jitter_max_seconds is None:
            jitter_max_seconds = DEFAULT_SCHEDULE_JITTER_MAX_SECONDS
        is_one_shot = is_one_shot_trigger(trigger)
        if schedule_kind == "cron" and not cron_expression:
            logger.warning(
                "Schedule trigger '%s' for AI %s missing cron expression",
                trigger.trigger_id,
                ai_instance_id,
            )
            return False
        if schedule_kind == "interval" and interval_seconds is None:
            logger.warning(
                "Schedule trigger '%s' for AI %s missing interval_seconds",
                trigger.trigger_id,
                ai_instance_id,
            )
            return False

        normalized_last_triggered_at = normalize_datetime_utc(last_triggered_at)
        interval_anchor_at = normalized_last_triggered_at
        recovery_fire_at: datetime | None = None
        now = datetime.now(UTC)
        if schedule_kind == "interval":
            interval_anchor_at, recovery_fire_at = resolve_interval_schedule_state(
                last_triggered_at=normalized_last_triggered_at,
                interval_seconds=interval_seconds,
                misfire_grace_seconds=misfire_grace_seconds,
                catch_up_policy=catch_up_policy,
                now=now,
            )

        job_id = f"{ai_instance_id}:{trigger.trigger_id}"
        if durability != "durable":
            record_inactive_schedule_registration(
                jobs=self._jobs,
                job_runtime=self._job_runtime,
                scheduler_available=self.scheduler_available,
                scheduler=self._scheduler,
                stop_job_ownership=self._stop_job_ownership,
                job_id=job_id,
                ai_instance_id=ai_instance_id,
                trigger=trigger,
                schedule_kind=schedule_kind,
                cron_expression=cron_expression,
                interval_seconds=interval_seconds,
                timezone_name=timezone_name,
                misfire_grace_seconds=misfire_grace_seconds,
                coalesce=coalesce,
                max_instances=max_instances,
                durability=durability,
                reason="session_only_schedule_requires_ephemeral_runtime_owner",
            )
            logger.warning(
                "Schedule trigger %s requested %s durability, but persisted AIInstance triggers are durable-only; not registered",
                job_id,
                durability,
            )
            return False
        existing_metadata = self._jobs.get(job_id)
        if not isinstance(existing_metadata, dict):
            existing_metadata = {}
        existing_runtime = self._job_runtime.get(job_id)
        if not isinstance(existing_runtime, dict):
            existing_runtime = {}
        ownership_required = bool(distributed_ownership and self._distributed_ownership_enabled)
        existing_signature = extract_registration_signature(existing_metadata)
        requested_signature = {
            "schedule_kind": schedule_kind,
            "cron": cron_expression or None,
            "interval_seconds": interval_seconds,
            "timezone": timezone_name,
            "misfire_grace_seconds": misfire_grace_seconds,
            "coalesce": coalesce,
            "max_instances": max_instances,
            "distributed_ownership": ownership_required,
            "catch_up_policy": catch_up_policy,
            "missed_one_shot_policy": missed_one_shot_policy,
            "durability": durability,
            "jitter_enabled": jitter_enabled,
            "jitter_fraction": jitter_fraction,
            "jitter_max_seconds": jitter_max_seconds,
            "one_shot": is_one_shot,
        }
        if (
            existing_metadata
            and existing_runtime
            and self._scheduler_job_exists(job_id)
            and existing_signature == requested_signature
        ):
            existing_runtime["callback"] = callback
            existing_runtime["distributed_ownership"] = ownership_required
            if not ownership_required:
                existing_metadata["active"] = True
                existing_metadata.pop("reason", None)
            logger.info("Schedule trigger %s unchanged; preserving existing runtime registration", job_id)
            return True

        self._stop_job_ownership(job_id)
        previous_metadata = dict(existing_metadata)
        metadata = existing_metadata
        metadata.clear()
        metadata.update({
            "ai_instance_id": str(ai_instance_id),
            "trigger_id": trigger.trigger_id,
            "schedule_kind": schedule_kind,
            "cron": cron_expression or None,
            "interval_seconds": interval_seconds,
            "timezone": timezone_name,
            "misfire_grace_seconds": misfire_grace_seconds,
            "coalesce": coalesce,
            "max_instances": max_instances,
            "catch_up_policy": catch_up_policy,
            "missed_one_shot_policy": missed_one_shot_policy,
            "durability": durability,
            "jitter_enabled": jitter_enabled,
            "jitter_fraction": jitter_fraction,
            "jitter_max_seconds": jitter_max_seconds,
            "one_shot": is_one_shot,
            "active": False,
            "running": bool(previous_metadata.get("running", False)),
            "queued_run": bool(previous_metadata.get("queued_run", False)),
            "queued_count": int(previous_metadata.get("queued_count") or 0),
            "last_started_at": previous_metadata.get("last_started_at"),
            "last_finished_at": previous_metadata.get("last_finished_at"),
            "last_error": previous_metadata.get("last_error"),
        })
        overlap_dropped_count = int(
            existing_runtime.get("overlap_dropped_count")
            or previous_metadata.get("overlap_dropped_count")
            or 0
        )
        if overlap_dropped_count:
            metadata["overlap_dropped_count"] = overlap_dropped_count
        last_skipped_at = previous_metadata.get("last_skipped_at")
        if last_skipped_at:
            metadata["last_skipped_at"] = last_skipped_at
        self._jobs[job_id] = metadata
        lock = existing_runtime.get("lock")
        if not isinstance(lock, asyncio.Lock):
            lock = asyncio.Lock()
        self._job_runtime[job_id] = {
            "lock": lock,
            "overlap_dropped_count": overlap_dropped_count,
            "distributed_ownership": ownership_required,
            "callback": callback,
        }
        if not self.scheduler_available:
            logger.warning(
                "Schedule trigger '%s' stored but scheduler is unavailable. Install APScheduler to enable it.",
                job_id,
            )
            return False

        schedule_trigger = build_schedule_trigger(
            scheduler_available=self.scheduler_available,
            cron_trigger_cls=self._cron_trigger_cls,
            interval_trigger_cls=self._interval_trigger_cls,
            schedule_kind=schedule_kind,
            cron_expression=cron_expression,
            interval_seconds=interval_seconds,
            timezone=timezone_name,
            interval_anchor_at=interval_anchor_at,
            logger=logger,
        )
        if not schedule_trigger:
            logger.error(
                "Invalid schedule config for trigger '%s' (kind=%s, cron=%s, interval=%s)",
                trigger.trigger_id,
                schedule_kind,
                cron_expression,
                interval_seconds,
            )
            return False
        if schedule_kind == "cron":
            recovery_fire_at = resolve_cron_recovery_fire_at(
                schedule_trigger=schedule_trigger,
                last_triggered_at=normalized_last_triggered_at,
                misfire_grace_seconds=misfire_grace_seconds,
                catch_up_policy=catch_up_policy,
                now=now,
            )

        if is_one_shot and recovery_fire_at is not None and missed_one_shot_policy != "auto_run":
            metadata["missed_one_shot_at"] = recovery_fire_at.isoformat()
            metadata["missed_one_shot_policy"] = missed_one_shot_policy
            metadata["missed_one_shot_requires_confirmation"] = missed_one_shot_policy == "confirm"
            metadata["last_skipped_at"] = datetime.now(UTC).isoformat()
            metadata["last_skipped_reason"] = f"missed_one_shot_{missed_one_shot_policy}"
            logger.warning(
                "Schedule trigger %s missed one-shot fire at %s; policy=%s, automatic recovery suppressed",
                job_id,
                recovery_fire_at.isoformat(),
                missed_one_shot_policy,
            )
            recovery_fire_at = None

        jitter_delay_seconds, jitter_reason = resolve_jitter_delay_seconds(
            job_id=job_id,
            schedule_kind=schedule_kind,
            interval_seconds=interval_seconds,
            schedule_trigger=schedule_trigger,
            jitter_enabled=jitter_enabled,
            jitter_fraction=jitter_fraction,
            jitter_max_seconds=jitter_max_seconds,
            is_one_shot=is_one_shot,
            now=now,
        )
        metadata["jitter_delay_seconds"] = jitter_delay_seconds
        metadata["jitter_reason"] = jitter_reason
        runtime_for_jitter = self._job_runtime.get(job_id)
        if isinstance(runtime_for_jitter, dict):
            runtime_for_jitter["jitter_delay_seconds"] = jitter_delay_seconds
            runtime_for_jitter["jitter_reason"] = jitter_reason

        def _scheduler_is_running() -> bool:
            return self.scheduler_available and bool(getattr(self._scheduler, "running", False))

        _dispatch_wrapper = build_schedule_dispatch_wrapper(
            job_id=job_id,
            metadata=metadata,
            job_runtime=self._job_runtime,
            callback=callback,
            runtime_policy=self._runtime_policy,
            scheduler_is_running=_scheduler_is_running,
            logger=logger,
        )

        self._scheduler.add_job(  # type: ignore[call-arg]
            _dispatch_wrapper,
            schedule_trigger,
            id=job_id,
            replace_existing=True,
            name=f"Trigger {trigger.trigger_id} for {ai_instance_id}",
            misfire_grace_time=misfire_grace_seconds,
            coalesce=coalesce,
            max_instances=max_instances,
        )
        next_run_at = None
        get_next_fire_time = getattr(schedule_trigger, "get_next_fire_time", None)
        if callable(get_next_fire_time):
            try:
                next_run_at = get_next_fire_time(None, now)
            except Exception:
                logger.debug("Unable to compute next schedule fire time for %s", job_id, exc_info=True)
        if next_run_at is not None:
            normalized_next_run_at = normalize_datetime_utc(next_run_at)
            if normalized_next_run_at is not None:
                metadata["next_run_at"] = normalized_next_run_at.isoformat()
        else:
            metadata.pop("next_run_at", None)
        if ownership_required:
            metadata["reason"] = "awaiting_scheduler_ownership"
            self._start_job_ownership(
                job_id=job_id,
                metadata=metadata,
                dispatch_wrapper=_dispatch_wrapper,
                recovery_fire_at=recovery_fire_at,
            )
        else:
            metadata["active"] = True
        logger.info(
            "Registered schedule trigger %s (kind=%s, cron=%s, interval=%s, misfire_grace=%s, coalesce=%s, max_instances=%s)",
            job_id,
            schedule_kind,
            cron_expression or "-",
            interval_seconds if interval_seconds is not None else "-",
            misfire_grace_seconds,
            coalesce,
            max_instances,
        )
        if recovery_fire_at is not None and not ownership_required:
            logger.info(
                "Recovered missed schedule trigger %s at startup/reload (scheduled_at=%s)",
                job_id,
                recovery_fire_at.isoformat(),
            )
            asyncio.create_task(_dispatch_wrapper(suppress_jitter=True))
        return True

    def _scheduler_job_exists(self, job_id: str) -> bool:
        if not self.scheduler_available:
            return False
        get_job = getattr(self._scheduler, "get_job", None)
        if callable(get_job):
            try:
                return get_job(job_id) is not None
            except Exception:
                return False
        jobs = getattr(self._scheduler, "jobs", None)
        if isinstance(jobs, dict):
            return job_id in jobs
        return job_id in self._jobs

    def _start_job_ownership(
        self,
        *,
        job_id: str,
        metadata: dict[str, Any],
        dispatch_wrapper,
        recovery_fire_at: datetime | None,
    ) -> None:
        self._ownership_supervisor.start(
            job_id=job_id,
            metadata=metadata,
            dispatch_wrapper=dispatch_wrapper,
            recovery_fire_at=recovery_fire_at,
        )

    def _stop_job_ownership(self, job_id: str) -> asyncio.Task[Any] | None:
        return self._ownership_supervisor.stop(job_id)

    def _sync_next_run_at_from_live_jobs(self) -> None:
        """Refresh cached ``next_run_at`` from the live scheduler jobs.

        Registration writes ``next_run_at`` once; without this sync every fire
        leaves the cached value in the past and status projections mislabel the
        trigger as due-now.
        """

        if not self.scheduler_available or not getattr(self._scheduler, "running", False):
            # Before start() APScheduler keeps jobs pending without a computed
            # next_run_time; the registration-time snapshot is the best value.
            return
        get_job = getattr(self._scheduler, "get_job", None)
        if not callable(get_job):
            return
        for job_id, metadata in self._jobs.items():
            if not isinstance(metadata, dict) or "next_run_at" not in metadata:
                continue
            try:
                job = get_job(job_id)
            except Exception:
                logger.debug("Unable to read live scheduler job %s", job_id, exc_info=True)
                continue
            if job is None:
                # Job left the scheduler (exhausted one-shot / removed); a stale
                # next_run_at would keep projecting a past fire time.
                metadata.pop("next_run_at", None)
                continue
            next_run_time = normalize_datetime_utc(getattr(job, "next_run_time", None))
            if next_run_time is not None:
                metadata["next_run_at"] = next_run_time.isoformat()

    def list_jobs(self, *, active_only: bool = False) -> dict[str, dict[str, Any]]:
        """Expose registered jobs primarily for diagnostics/tests."""

        if active_only and not self.scheduler_available:
            return {}
        self._sync_next_run_at_from_live_jobs()
        if not active_only:
            return dict(self._jobs)
        return {job_id: meta for job_id, meta in self._jobs.items() if meta.get("active")}

    def prune_jobs_for_instance(self, ai_instance_id: UUID, active_trigger_ids: set[str]) -> int:
        """Remove schedule jobs that no longer exist for an AI instance."""

        prefix = f"{ai_instance_id}:"
        removed = 0
        for job_id in list(self._jobs.keys()):
            if not job_id.startswith(prefix):
                continue
            trigger_id = job_id[len(prefix) :]
            if trigger_id in active_trigger_ids:
                continue
            metadata = self._jobs.get(job_id)
            if isinstance(metadata, dict):
                metadata["active"] = False
                metadata["queued_run"] = False
                metadata["queued_count"] = 0
                metadata["reason"] = "job_pruned"
            self._stop_job_ownership(job_id)
            self._jobs.pop(job_id, None)
            self._job_runtime.pop(job_id, None)
            if self.scheduler_available:
                try:
                    self._scheduler.remove_job(job_id)  # type: ignore[call-arg]
                except Exception:
                    logger.warning("Failed to remove scheduler job %s", job_id)
            removed += 1
        return removed

    async def stop(self) -> None:
        policy_task = self._runtime_policy.stop()
        if isinstance(policy_task, asyncio.Task):
            result = await asyncio.gather(policy_task, return_exceptions=True)
            if result and isinstance(result[0], Exception) and not isinstance(result[0], asyncio.CancelledError):
                logger.warning("Scheduler runtime policy poller stopped with error: %s", result[0])

        ownership_tasks: list[asyncio.Task[Any]] = []
        for job_id in list(self._job_runtime.keys()):
            task = self._stop_job_ownership(job_id)
            if isinstance(task, asyncio.Task):
                ownership_tasks.append(task)

        if ownership_tasks:
            results = await asyncio.gather(*ownership_tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, asyncio.CancelledError):
                    continue
                if isinstance(result, Exception):
                    logger.warning("Scheduler ownership task stopped with error: %s", result)

        if self.scheduler_available:
            shutdown = getattr(self._scheduler, "shutdown", None)
            if callable(shutdown):
                with suppress(Exception):
                    shutdown(wait=False)

        self._jobs.clear()
        self._job_runtime.clear()
