"""Schedule trigger runtime policy helpers.

This module is an extraction seam for `SchedulerService`: it owns pure policy
calculation only. Runtime registration, APScheduler job lifecycle, distributed
ownership, and dispatch execution remain owned by `scheduler_service.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from kait_os_main.core.common.env_flags import env_float, env_int
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.schemas.cognitive_architecture import TriggerDefinition

SCHEDULE_RUNTIME_POLICY_POLL_SECONDS = env_float(
    "KAIT_SCHEDULE_RUNTIME_POLICY_POLL_SECONDS", 1.0, minimum=0.1
)
DEFAULT_SCHEDULE_JITTER_FRACTION = env_float("KAIT_SCHEDULE_JITTER_FRACTION", 0.1, minimum=0.0)
DEFAULT_SCHEDULE_JITTER_MAX_SECONDS = env_int("KAIT_SCHEDULE_JITTER_MAX_SECONDS", 900, minimum=0)
SCHEDULE_DISABLE_ENV_KEYS = (
    "KAIT_DISABLE_SCHEDULE_TRIGGERS",
    "KAIT_TRIGGER_SCHEDULER_DISABLED",
)
SCHEDULE_ENABLE_ENV_KEYS = (
    "KAIT_SCHEDULE_TRIGGERS_ENABLED",
    "KAIT_TRIGGER_SCHEDULER_ENABLED",
)


class ScheduleRuntimePolicyPoller:
    """Keeps schedule-job diagnostic metadata in sync with runtime kill switches."""

    def __init__(self, jobs: dict[str, dict[str, Any]]) -> None:
        self._jobs = jobs
        self._task: asyncio.Task[Any] | None = None
        self._stop_event: asyncio.Event | None = None
        self.enabled = True
        self.disabled_reason: str | None = None

    def start_if_available(self, *, scheduler_available: bool) -> None:
        if not scheduler_available:
            return
        if isinstance(self._task, asyncio.Task) and not self._task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        stop_event = asyncio.Event()
        self._stop_event = stop_event
        self._task = asyncio.create_task(
            self._run(stop_event),
            name="scheduler-runtime-policy-poller",
        )

    def stop(self) -> asyncio.Task[Any] | None:
        stop_event = self._stop_event
        if isinstance(stop_event, asyncio.Event):
            stop_event.set()
        self._stop_event = None
        task = self._task
        self._task = None
        if isinstance(task, asyncio.Task):
            task.cancel()
            return task
        return None

    def resolve_now(self) -> tuple[bool, str | None]:
        enabled, reason = resolve_runtime_policy_enabled()
        self.enabled = enabled
        self.disabled_reason = reason
        return enabled, reason

    async def _run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            enabled, reason = self.resolve_now()
            for metadata in self._jobs.values():
                metadata["runtime_policy_enabled"] = enabled
                if enabled:
                    metadata.pop("runtime_policy_reason", None)
                else:
                    metadata["runtime_policy_reason"] = reason or "schedule_runtime_disabled"
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=SCHEDULE_RUNTIME_POLICY_POLL_SECONDS)
            except asyncio.TimeoutError:
                continue


def build_schedule_dispatch_wrapper(
    *,
    job_id: str,
    metadata: dict[str, Any],
    job_runtime: dict[str, dict[str, Any]],
    callback: Any,
    runtime_policy: ScheduleRuntimePolicyPoller,
    scheduler_is_running,
    logger,
):
    """Build a dispatch wrapper with jitter, kill-switch, and overlap guards."""

    async def _dispatch_wrapper(*, suppress_jitter: bool = False):
        runtime_policy_enabled, runtime_policy_reason = runtime_policy.resolve_now()
        if not runtime_policy_enabled:
            mark_schedule_skip(
                metadata,
                reason=runtime_policy_reason or "schedule_runtime_disabled",
            )
            return

        runtime = job_runtime.setdefault(
            job_id,
            {
                "lock": asyncio.Lock(),
                "overlap_dropped_count": 0,
                "callback": callback,
            },
        )
        if not suppress_jitter:
            jitter_delay = float(runtime.get("jitter_delay_seconds") or 0.0)
            if jitter_delay > 0 and bool(scheduler_is_running()):
                metadata["jitter_sleep_started_at"] = datetime.now(UTC).isoformat()
                metadata["jitter_sleep_seconds"] = jitter_delay
                await asyncio.sleep(jitter_delay)
                runtime_policy_enabled, runtime_policy_reason = runtime_policy.resolve_now()
                if not runtime_policy_enabled:
                    mark_schedule_skip(
                        metadata,
                        reason=runtime_policy_reason or "schedule_runtime_disabled",
                    )
                    return

        lock = runtime.get("lock")
        if not isinstance(lock, asyncio.Lock):
            lock = asyncio.Lock()
            runtime["lock"] = lock

        if lock.locked():
            dropped_count = int(runtime.get("overlap_dropped_count") or 0) + 1
            runtime["overlap_dropped_count"] = dropped_count
            metadata["queued_run"] = False
            metadata["queued_count"] = 0
            metadata["overlap_dropped_count"] = dropped_count
            metadata["last_skipped_at"] = datetime.now(UTC).isoformat()
            logger.warning(
                "Schedule trigger %s fired while previous run is active; overlap dropped (count=%s)",
                job_id,
                dropped_count,
            )
            return

        async with lock:
            runtime_policy_enabled, runtime_policy_reason = runtime_policy.resolve_now()
            if not runtime_policy_enabled:
                mark_schedule_skip(
                    metadata,
                    reason=runtime_policy_reason or "schedule_runtime_disabled",
                )
                return

            if not metadata.get("active"):
                metadata["running"] = False
                metadata["queued_run"] = False
                metadata["queued_count"] = 0
                return

            metadata["running"] = True
            metadata["queued_run"] = False
            metadata["queued_count"] = 0
            metadata["last_started_at"] = datetime.now(UTC).isoformat()
            metadata["last_error"] = None
            callback_status = "completed"
            logger.info("Schedule trigger callback started: %s", job_id)
            try:
                current_callback = runtime.get("callback")
                if not callable(current_callback):
                    current_callback = callback
                await current_callback()
            except asyncio.CancelledError:
                callback_status = "cancelled"
                mark_schedule_cancelled(metadata, reason="callback_cancelled")
                logger.info("Schedule trigger callback cancelled: %s", job_id)
            except Exception as exc:
                callback_status = "error"
                metadata["last_error"] = str(exc)
                logger.exception("Schedule trigger callback failed: %s", job_id)
            finally:
                metadata["running"] = False
                metadata["last_finished_at"] = datetime.now(UTC).isoformat()
                logger.info("Schedule trigger callback finished: %s (status=%s)", job_id, callback_status)

    return _dispatch_wrapper


def resolve_runtime_policy_enabled() -> tuple[bool, str | None]:
    """Return whether schedule dispatch is currently allowed by env kill switches."""

    for key in SCHEDULE_DISABLE_ENV_KEYS:
        raw = os.getenv(key)
        if raw is not None and coerce_bool_value(raw, default=False):
            return False, f"{key}=true"
    for key in SCHEDULE_ENABLE_ENV_KEYS:
        raw = os.getenv(key)
        if raw is not None and not coerce_bool_value(raw, default=True):
            return False, f"{key}=false"
    return True, None


def mark_schedule_skip(metadata: dict[str, Any], *, reason: str) -> None:
    """Record a suppressed schedule dispatch without mutating storage owners."""

    metadata["running"] = False
    metadata["queued_run"] = False
    metadata["queued_count"] = 0
    metadata["last_skipped_at"] = datetime.now(UTC).isoformat()
    metadata["last_skipped_reason"] = reason


def mark_schedule_cancelled(metadata: dict[str, Any], *, reason: str) -> None:
    """Record an intentional schedule-dispatch cancellation as terminal metadata."""

    metadata["running"] = False
    metadata["queued_run"] = False
    metadata["queued_count"] = 0
    metadata["last_cancelled_at"] = datetime.now(UTC).isoformat()
    metadata["last_cancelled_reason"] = reason


def is_one_shot_trigger(trigger: TriggerDefinition) -> bool:
    max_invocations = getattr(trigger, "max_invocations", None)
    remaining_invocations = getattr(trigger, "remaining_invocations", None)
    return max_invocations == 1 or remaining_invocations == 1


def resolve_catch_up_policy(config: dict[str, Any]) -> str:
    raw_policy = str(config.get("catch_up_policy") or "").strip().lower()
    raw_policy = raw_policy.replace("-", "_")
    if raw_policy in {"skip", "none", "disabled", "off"}:
        return "skip"
    if raw_policy in {"single", "single_within_grace", "grace", "recover_once"}:
        return "single_within_grace"
    catch_up = config.get("catch_up")
    if catch_up is not None and not coerce_bool_value(catch_up, default=True):
        return "skip"
    return "single_within_grace"


def resolve_missed_one_shot_policy(config: dict[str, Any]) -> str:
    raw_policy = str(config.get("missed_one_shot_policy") or "").strip().lower()
    raw_policy = raw_policy.replace("-", "_")
    if raw_policy in {"auto", "auto_run", "run", "execute"}:
        return "auto_run"
    if raw_policy in {"skip", "expire", "drop"}:
        return "skip"
    return "confirm"


def resolve_schedule_durability(config: dict[str, Any]) -> str:
    raw_scope = str(config.get("durability") or config.get("scope") or "").strip().lower()
    raw_scope = raw_scope.replace("-", "_")
    durable_value = config.get("durable")
    if durable_value is not None and not coerce_bool_value(durable_value, default=True):
        return "session_only"
    if raw_scope in {"session", "session_only", "ephemeral", "runtime", "memory"}:
        return "session_only"
    return "durable"


def coerce_non_negative_float(value: Any, *, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if parsed >= 0 else default
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return default
        try:
            parsed = float(raw)
        except ValueError:
            return default
        return parsed if parsed >= 0 else default
    return default


def resolve_jitter_delay_seconds(
    *,
    job_id: str,
    schedule_kind: str,
    interval_seconds: int | None,
    schedule_trigger: Any,
    jitter_enabled: bool,
    jitter_fraction: float,
    jitter_max_seconds: int,
    is_one_shot: bool,
    now: datetime,
) -> tuple[float, str]:
    if is_one_shot:
        return 0.0, "one_shot_no_forward_jitter"
    if not jitter_enabled:
        return 0.0, "disabled"
    if jitter_fraction <= 0 or jitter_max_seconds <= 0:
        return 0.0, "zero_bound"
    if schedule_kind == "interval":
        base_interval = float(interval_seconds or 0)
    else:
        base_interval = _estimate_cron_interval_seconds(schedule_trigger, now) or 0.0
    if base_interval <= 0:
        return 0.0, "interval_unavailable"
    delay = min(_stable_fraction(job_id) * jitter_fraction * base_interval, float(jitter_max_seconds))
    return delay, "deterministic_forward" if delay > 0 else "zero_hash"


def _stable_fraction(seed: str) -> float:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0x1_0000_0000


def _estimate_cron_interval_seconds(schedule_trigger: Any, now: datetime) -> float | None:
    get_next_fire_time = getattr(schedule_trigger, "get_next_fire_time", None)
    if not callable(get_next_fire_time):
        return None
    first = _normalize_datetime_utc(get_next_fire_time(None, now))
    if first is None:
        return None
    second = _normalize_datetime_utc(get_next_fire_time(first, first))
    if second is None or second <= first:
        return None
    return (second - first).total_seconds()


def extract_registration_signature(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "schedule_kind": metadata.get("schedule_kind"),
        "cron": metadata.get("cron"),
        "interval_seconds": metadata.get("interval_seconds"),
        "timezone": metadata.get("timezone"),
        "misfire_grace_seconds": metadata.get("misfire_grace_seconds"),
        "coalesce": metadata.get("coalesce"),
        "max_instances": metadata.get("max_instances"),
        "distributed_ownership": bool(metadata.get("distributed_ownership")),
        "catch_up_policy": metadata.get("catch_up_policy"),
        "missed_one_shot_policy": metadata.get("missed_one_shot_policy"),
        "durability": metadata.get("durability"),
        "jitter_enabled": metadata.get("jitter_enabled"),
        "jitter_fraction": metadata.get("jitter_fraction"),
        "jitter_max_seconds": metadata.get("jitter_max_seconds"),
        "one_shot": bool(metadata.get("one_shot")),
    }


_CRONTAB_WEEKDAY_NAMES = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
_CRONTAB_WEEKDAY_INDEX = {name: index for index, name in enumerate(_CRONTAB_WEEKDAY_NAMES)}
_CRONTAB_WEEKDAY_INDEX.update({str(index): index for index in range(7)})
_CRONTAB_WEEKDAY_INDEX["7"] = 0
_APSCHEDULER_NAMED_WEEKDAY_ORDER = {
    name: index for index, name in enumerate(("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"))
}
_CRONTAB_WEEKDAY_SEGMENT_RE = re.compile(
    r"^(?P<start>\*|[A-Z]{3}|[0-7])"
    r"(?:-(?P<end>[A-Z]{3}|[0-7]))?"
    r"(?:/(?P<step>[1-9]\d*))?$"
)


def normalize_crontab_weekday_field_for_apscheduler(day_of_week: str) -> str:
    """Translate standard crontab weekday numbering to APScheduler names.

    Persisted/public KAIT cron expressions use ordinary crontab numbering
    (Sunday=0 or 7, Monday=1). APScheduler uses Monday=0 for numeric weekday
    fields, so passing a numeric expression through unchanged shifts it by one
    day. Only numeric-bearing fields are translated; named fields already have
    identical meaning in both contracts. Unknown syntax is returned unchanged
    so APScheduler remains the validation authority.
    """

    raw = str(day_of_week or "").strip()
    if not raw or not re.search(r"\d", raw):
        return raw

    resolved: set[int] = set()
    for segment_raw in raw.upper().split(","):
        segment = segment_raw.strip()
        match = _CRONTAB_WEEKDAY_SEGMENT_RE.fullmatch(segment)
        if match is None:
            return raw

        start_token = match.group("start")
        end_token = match.group("end")
        step_token = match.group("step")
        step = int(step_token or "1")

        if start_token == "*":
            if end_token is not None:
                return raw
            values = list(range(7))
        elif end_token is None:
            start = _CRONTAB_WEEKDAY_INDEX.get(start_token)
            if start is None:
                return raw
            if step_token is None:
                values = [start]
            elif start_token.isdigit():
                numeric_start = int(start_token)
                values = [value % 7 for value in range(numeric_start, 8, step)]
                step = 1
            else:
                # APScheduler silently ignores steps on named weekday atoms.
                # Preserve the raw expression instead of canonizing that quirk.
                return raw
        elif start_token.isdigit() and end_token.isdigit():
            numeric_start = int(start_token)
            numeric_end = int(end_token)
            if numeric_start > numeric_end:
                return raw
            values = [value % 7 for value in range(numeric_start, numeric_end + 1)]
        elif not start_token.isdigit() and not end_token.isdigit():
            if step_token is not None:
                return raw
            named_start = _APSCHEDULER_NAMED_WEEKDAY_ORDER.get(start_token)
            named_end = _APSCHEDULER_NAMED_WEEKDAY_ORDER.get(end_token)
            if named_start is None or named_end is None or named_start > named_end:
                return raw
            apscheduler_names = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
            values = [_CRONTAB_WEEKDAY_INDEX[name] for name in apscheduler_names[named_start:named_end + 1]]
        else:
            return raw

        resolved.update(values[::step])

    if len(resolved) == 7:
        return "*"
    return ",".join(_CRONTAB_WEEKDAY_NAMES[index] for index in range(7) if index in resolved)


def normalize_crontab_expression_for_apscheduler(cron_expression: str) -> str:
    raw = str(cron_expression or "")
    parts = raw.split()
    if len(parts) not in {5, 6}:
        return raw
    parts[-1] = normalize_crontab_weekday_field_for_apscheduler(parts[-1])
    return " ".join(parts)


def build_schedule_trigger(
    *,
    scheduler_available: bool,
    cron_trigger_cls: Any,
    interval_trigger_cls: Any,
    schedule_kind: str,
    cron_expression: str,
    interval_seconds: int | None,
    timezone: str | None,
    interval_anchor_at: datetime | None,
    logger,
):
    if not scheduler_available:
        return None

    if schedule_kind == "interval":
        if interval_seconds is None:
            return None
        try:
            kwargs: dict[str, Any] = {"seconds": interval_seconds}
            if timezone:
                kwargs["timezone"] = timezone
            if interval_anchor_at is not None:
                kwargs["start_date"] = interval_anchor_at
            return interval_trigger_cls(**kwargs)
        except Exception:
            logger.exception("Failed to parse interval schedule: %s seconds", interval_seconds)
            return None

    scheduler_cron_expression = normalize_crontab_expression_for_apscheduler(cron_expression)
    parts = scheduler_cron_expression.split()
    try:
        if len(parts) == 5:
            kwargs = {"timezone": timezone} if timezone else {}
            return cron_trigger_cls.from_crontab(scheduler_cron_expression, **kwargs)
        if len(parts) == 6:
            second, minute, hour, day, month, day_of_week = parts
            kwargs = {
                "second": second,
                "minute": minute,
                "hour": hour,
                "day": day,
                "month": month,
                "day_of_week": day_of_week,
            }
            if timezone:
                kwargs["timezone"] = timezone
            return cron_trigger_cls(**kwargs)
    except Exception:
        logger.exception("Failed to parse cron expression: %s", cron_expression)
        return None

    logger.error("Unsupported cron expression '%s'", cron_expression)
    return None


def resolve_interval_schedule_state(
    *,
    last_triggered_at: datetime | None,
    interval_seconds: int | None,
    misfire_grace_seconds: int,
    catch_up_policy: str,
    now: datetime,
) -> tuple[datetime | None, datetime | None]:
    if last_triggered_at is None or interval_seconds is None:
        return last_triggered_at, None
    if last_triggered_at >= now:
        return last_triggered_at, None

    elapsed_seconds = (now - last_triggered_at).total_seconds()
    missed_count = int(elapsed_seconds // interval_seconds)
    if missed_count < 1:
        return last_triggered_at, None

    latest_due = last_triggered_at + timedelta(seconds=interval_seconds * missed_count)
    if latest_due > now:
        return last_triggered_at, None
    next_from_now = now + timedelta(seconds=interval_seconds)
    if catch_up_policy == "skip":
        return next_from_now, None
    if (now - latest_due).total_seconds() > misfire_grace_seconds:
        return next_from_now, None
    return next_from_now, latest_due


def resolve_cron_recovery_fire_at(
    *,
    schedule_trigger: Any,
    last_triggered_at: datetime | None,
    misfire_grace_seconds: int,
    catch_up_policy: str,
    now: datetime,
) -> datetime | None:
    if catch_up_policy == "skip":
        return None
    if last_triggered_at is None or misfire_grace_seconds <= 0:
        return None
    get_next_fire_time = getattr(schedule_trigger, "get_next_fire_time", None)
    if not callable(get_next_fire_time):
        return None

    cutoff = max(last_triggered_at, now - timedelta(seconds=misfire_grace_seconds))
    latest_due: datetime | None = None
    previous_fire_time: datetime | None = None
    probe_time = cutoff
    for _ in range(1024):
        candidate = _normalize_datetime_utc(get_next_fire_time(previous_fire_time, probe_time))
        if candidate is None or candidate > now:
            break
        latest_due = candidate
        previous_fire_time = candidate
        probe_time = candidate
    return latest_due


def record_inactive_schedule_registration(
    *,
    jobs: dict[str, dict[str, Any]],
    job_runtime: dict[str, dict[str, Any]],
    scheduler_available: bool,
    scheduler: Any,
    stop_job_ownership,
    job_id: str,
    ai_instance_id: UUID,
    trigger: TriggerDefinition,
    schedule_kind: str,
    cron_expression: str,
    interval_seconds: int | None,
    timezone_name: str | None,
    misfire_grace_seconds: int,
    coalesce: bool,
    max_instances: int,
    durability: str,
    reason: str,
) -> None:
    stop_job_ownership(job_id)
    if scheduler_available:
        remove_job = getattr(scheduler, "remove_job", None)
        if callable(remove_job):
            with suppress(Exception):
                remove_job(job_id)
    job_runtime.pop(job_id, None)
    jobs[job_id] = {
        "ai_instance_id": str(ai_instance_id),
        "trigger_id": trigger.trigger_id,
        "schedule_kind": schedule_kind,
        "cron": cron_expression or None,
        "interval_seconds": interval_seconds,
        "timezone": timezone_name,
        "misfire_grace_seconds": misfire_grace_seconds,
        "coalesce": coalesce,
        "max_instances": max_instances,
        "durability": durability,
        "active": False,
        "running": False,
        "queued_run": False,
        "queued_count": 0,
        "reason": reason,
    }


def normalize_datetime_utc(value: datetime | None) -> datetime | None:
    return _normalize_datetime_utc(value)


def coerce_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = int(raw)
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


def _normalize_datetime_utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
