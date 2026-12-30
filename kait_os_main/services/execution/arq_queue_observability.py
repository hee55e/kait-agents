from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from typing import Any

from arq.jobs import DeserializationError, deserialize_job

from kait_os_main.core.common.observability import (
    emit_execution_trace,
    record_performance_budget_probe,
)
from kait_os_main.core.runtime.arq_queue import build_arq_queue_ready_at as build_arq_queue_ready_at
from kait_os_main.services.execution.pipeline_interrupted_contract import TERMINAL_EXECUTION_STATUSES


def _parse_utc_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def record_arq_queue_wait(
    logger: logging.Logger,
    *,
    queue_name: str,
    job_name: str,
    queue_ready_at: str | None,
    worker_max_jobs: int | None = None,
    now: datetime | None = None,
    execution_id: str | None = None,
    job_id: str | None = None,
) -> float | None:
    ready_at = _parse_utc_timestamp(queue_ready_at)
    if ready_at is None:
        return None

    observed_at = now or datetime.now(UTC)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    observed_at = observed_at.astimezone(UTC)
    duration_ms = max(0.0, (observed_at - ready_at).total_seconds() * 1000)
    normalized_execution_id = str(execution_id or "").strip() or None
    normalized_job_id = str(job_id or "").strip() or None
    trace_fields: dict[str, Any] = {
        "queue_name": queue_name,
        "job_name": job_name,
        "worker_max_jobs": worker_max_jobs,
        "queue_ready_at": ready_at.isoformat(),
        "worker_started_at": observed_at.isoformat(),
        "duration_ms": round(duration_ms, 3),
    }
    if normalized_execution_id:
        trace_fields["execution_id"] = normalized_execution_id
    if normalized_job_id:
        trace_fields["job_id"] = normalized_job_id
    emit_execution_trace("arq.queue_wait", status="ok", **trace_fields)

    operation = f"{queue_name}:{job_name}"
    record_performance_budget_probe(
        logger,
        budget_name="arq_queue_wait",
        operation=operation,
        duration_ms=duration_ms,
        extra_fields=trace_fields,
    )
    return duration_ms


def emit_arq_worker_capacity_trace(
    logger: logging.Logger,
    *,
    worker_name: str,
    queue_name: str,
    max_jobs: int,
    job_timeout: int | float | None,
    poll_delay: int | float | None = None,
    process_count: int = 1,
    process_index: int = 1,
    cron_enabled: bool = True,
) -> None:
    normalized_process_count = max(1, int(process_count or 1))
    normalized_process_index = max(1, int(process_index or 1))
    effective_capacity = max(1, int(max_jobs or 1)) * normalized_process_count
    payload = {
        "status": "info",
        "worker_name": worker_name,
        "queue_name": queue_name,
        "max_jobs": max_jobs,
        "process_count": normalized_process_count,
        "process_index": normalized_process_index,
        "effective_capacity": effective_capacity,
        "cron_enabled": bool(cron_enabled),
        "job_timeout": job_timeout,
        "poll_delay": poll_delay,
    }
    emit_execution_trace("arq.worker.capacity", **payload)
    logger.info(
        "[ArqWorkerCapacity] worker=%s queue=%s process=%s/%s max_jobs=%s effective_capacity=%s cron_enabled=%s job_timeout=%s poll_delay=%s",
        worker_name,
        queue_name,
        normalized_process_index,
        normalized_process_count,
        max_jobs,
        effective_capacity,
        bool(cron_enabled),
        job_timeout,
        poll_delay,
    )


ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS = 6 * 60 * 60
_ALLOWED_STALE_EXECUTIONLESS_CRON_FUNCTIONS = frozenset({"cron:recover_expired_execution_leases"})


def classify_arq_job_payload(payload: Any) -> dict[str, Any]:
    """Decode an ARQ payload without conflating valid executionless jobs with corruption."""
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        return {"deserialized": False, "function": None, "args": None, "execution_id": None}
    try:
        job_def = deserialize_job(bytes(payload))
    except (DeserializationError, Exception):
        return {"deserialized": False, "function": None, "args": None, "execution_id": None}

    function = str(getattr(job_def, "function", "") or "").strip() or None
    args = getattr(job_def, "args", None)
    normalized_args = args if isinstance(args, tuple) else None
    execution_id = None
    if normalized_args:
        value = normalized_args[0]
        if value not in (None, ""):
            execution_id = str(value)
    return {
        "deserialized": True,
        "function": function,
        "args": normalized_args,
        "execution_id": execution_id,
    }


def is_allowlisted_executionless_cron_job(*, job_id: str, payload_info: dict[str, Any]) -> bool:
    function = str(payload_info.get("function") or "").strip()
    return bool(
        payload_info.get("deserialized")
        and payload_info.get("execution_id") is None
        and payload_info.get("args") == ()
        and function in _ALLOWED_STALE_EXECUTIONLESS_CRON_FUNCTIONS
        and str(job_id or "").startswith(f"{function}:")
    )


def _decode_arq_job_payload_execution_id(payload: Any) -> str | None:
    return classify_arq_job_payload(payload).get("execution_id")


def arq_queue_score_age_seconds(score: Any, *, now: datetime) -> float | None:
    """Return queue age only for a finite ARQ millisecond timestamp."""
    try:
        score_ms = float(score)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(score_ms):
        return None
    observed_at = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return max(0.0, (observed_at.astimezone(UTC).timestamp() * 1000 - score_ms) / 1000.0)


async def _lookup_execution_status(db_session: Any, execution_id: str) -> str | None:
    if db_session is None or not execution_id:
        return None
    from sqlalchemy import text

    result = await db_session.execute(
        text("SELECT status FROM execution_states WHERE execution_id = :execution_id"),
        {"execution_id": execution_id},
    )
    row = result.first()
    if row is None:
        return None
    value = row[0] if isinstance(row, tuple) else getattr(row, "status", None)
    normalized = str(value or "").strip().lower()
    return normalized or None


async def _remove_arq_marker(
    redis: Any,
    *,
    job_id: str,
    queue_name: str,
    queue_member: Any,
    remove_job_payload: bool,
) -> tuple[int, int, int]:
    removed_queue = int(await redis.zrem(queue_name, queue_member) or 0)
    removed_in_progress = int(await redis.delete(f"arq:in-progress:{job_id}") or 0)
    removed_payload = 0
    if remove_job_payload:
        removed_payload = int(await redis.delete(f"arq:job:{job_id}") or 0)
    return removed_queue, removed_in_progress, removed_payload


async def cleanup_orphaned_arq_queue_entries(
    redis: Any,
    logger: logging.Logger,
    *,
    queue_name: str,
    scan_limit: int = 1000,
    orphan_in_progress_min_ttl_seconds: int = 60 * 60 * 24,
    db_session: Any = None,
    cleanup_terminal_execution_jobs: bool = False,
    remove_terminal_job_payload: bool = False,
    stale_executionless_cron_min_age_seconds: int = ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS,
    now: datetime | None = None,
) -> int:
    """Remove ARQ queue zset members whose job payload no longer exists.

    ARQ stores runnable job ids in the queue zset and payloads under
    ``arq:job:<job_id>``. A queue member without a payload cannot be executed
    by a worker, but it still inflates queue depth and diagnostics. Old
    ``arq:in-progress`` markers with no payload can also survive for the worker
    job timeout duration; only long-lived no-payload markers are removed.

    Payload-bearing executionless jobs are preserved by default. The sole
    automatic exception is an explicitly allowlisted cron residue whose
    function, job-id prefix, empty args, in-progress marker, and conservative
    queue-age threshold all match.
    """

    normalized_limit = max(1, int(scan_limit or 1))
    min_ttl = max(1, int(orphan_in_progress_min_ttl_seconds or 1))
    stale_cron_min_age = max(1, int(stale_executionless_cron_min_age_seconds or 1))
    observed_at = now or datetime.now(UTC)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    observed_at = observed_at.astimezone(UTC)
    try:
        members = await redis.zrange(queue_name, 0, normalized_limit - 1)
    except Exception as exc:
        emit_execution_trace(
            "arq.queue_orphan_cleanup",
            status="error",
            queue_name=queue_name,
            scan_limit=normalized_limit,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        logger.warning("[ArqQueueCleanup] failed to scan queue=%s: %s", queue_name, exc)
        return 0

    removed = 0
    scanned = 0
    removed_in_progress = 0
    scanned_in_progress = 0
    removed_terminal_queue = 0
    removed_terminal_in_progress = 0
    removed_terminal_payload = 0
    scanned_payload_count = 0
    payload_deserialize_failure_count = 0
    scanned_executionless_cron_count = 0
    removed_executionless_cron_queue = 0
    removed_executionless_cron_in_progress = 0
    removed_executionless_cron_payload = 0

    def _total_removed() -> int:
        return (
            removed
            + removed_in_progress
            + removed_terminal_queue
            + removed_terminal_in_progress
            + removed_terminal_payload
            + removed_executionless_cron_queue
            + removed_executionless_cron_in_progress
            + removed_executionless_cron_payload
        )

    for member in members or []:
        scanned += 1
        if isinstance(member, bytes):
            job_id = member.decode("utf-8", errors="replace")
            queue_member = member
        else:
            job_id = str(member)
            queue_member = member
        if not job_id:
            continue
        payload: Any = None
        try:
            payload = await redis.get(f"arq:job:{job_id}")
        except Exception as exc:
            emit_execution_trace(
                "arq.queue_orphan_cleanup",
                status="error",
                queue_name=queue_name,
                scan_limit=normalized_limit,
                scanned_count=scanned,
                removed_count=removed,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            logger.warning("[ArqQueueCleanup] failed to inspect job payload queue=%s job_id=%s: %s", queue_name, job_id, exc)
            return _total_removed()
        if payload is not None:
            scanned_payload_count += 1
            payload_info = classify_arq_job_payload(payload)
            if not payload_info["deserialized"]:
                payload_deserialize_failure_count += 1
                continue

            execution_id = payload_info.get("execution_id")
            if cleanup_terminal_execution_jobs and db_session is not None and execution_id:
                try:
                    execution_status = await _lookup_execution_status(db_session, execution_id)
                except Exception as exc:
                    emit_execution_trace(
                        "arq.queue_orphan_cleanup",
                        status="error",
                        queue_name=queue_name,
                        scan_limit=normalized_limit,
                        scanned_count=scanned,
                        removed_count=removed,
                        removed_terminal_queue_count=removed_terminal_queue,
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                    logger.warning(
                        "[ArqQueueCleanup] failed to inspect execution status queue=%s job_id=%s execution_id=%s: %s",
                        queue_name,
                        job_id,
                        execution_id,
                        exc,
                    )
                    return _total_removed()
                if execution_status in TERMINAL_EXECUTION_STATUSES:
                    try:
                        q_removed, ip_removed, payload_removed = await _remove_arq_marker(
                            redis,
                            job_id=job_id,
                            queue_name=queue_name,
                            queue_member=queue_member,
                            remove_job_payload=remove_terminal_job_payload,
                        )
                        removed_terminal_queue += q_removed
                        removed_terminal_in_progress += ip_removed
                        removed_terminal_payload += payload_removed
                    except Exception as exc:
                        emit_execution_trace(
                            "arq.queue_orphan_cleanup",
                            status="error",
                            queue_name=queue_name,
                            scan_limit=normalized_limit,
                            scanned_count=scanned,
                            removed_count=removed,
                            removed_terminal_queue_count=removed_terminal_queue,
                            removed_terminal_in_progress_count=removed_terminal_in_progress,
                            error_type=type(exc).__name__,
                            error_message=str(exc),
                        )
                        logger.warning(
                            "[ArqQueueCleanup] failed to remove terminal-state queue=%s job_id=%s execution_id=%s status=%s: %s",
                            queue_name,
                            job_id,
                            execution_id,
                            execution_status,
                            exc,
                        )
                        return _total_removed()
                    continue

            if is_allowlisted_executionless_cron_job(job_id=job_id, payload_info=payload_info):
                scanned_executionless_cron_count += 1
                try:
                    in_progress_key = f"arq:in-progress:{job_id}"
                    in_progress_ttl = await redis.ttl(in_progress_key)
                    queue_score = await redis.zscore(queue_name, queue_member)
                    queue_age_seconds = arq_queue_score_age_seconds(queue_score, now=observed_at)
                    in_progress_exists = isinstance(in_progress_ttl, int) and in_progress_ttl != -2
                    if in_progress_exists and queue_age_seconds is not None and queue_age_seconds >= stale_cron_min_age:
                        q_removed, ip_removed, payload_removed = await _remove_arq_marker(
                            redis,
                            job_id=job_id,
                            queue_name=queue_name,
                            queue_member=queue_member,
                            remove_job_payload=True,
                        )
                        removed_executionless_cron_queue += q_removed
                        removed_executionless_cron_in_progress += ip_removed
                        removed_executionless_cron_payload += payload_removed
                except Exception as exc:
                    emit_execution_trace(
                        "arq.queue_orphan_cleanup",
                        status="error",
                        queue_name=queue_name,
                        scan_limit=normalized_limit,
                        scanned_count=scanned,
                        scanned_executionless_cron_count=scanned_executionless_cron_count,
                        removed_executionless_cron_queue_count=removed_executionless_cron_queue,
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                    logger.warning(
                        "[ArqQueueCleanup] failed to inspect/remove executionless cron residue queue=%s job_id=%s: %s",
                        queue_name,
                        job_id,
                        exc,
                    )
                    return _total_removed()
            continue
        try:
            removed += int(await redis.zrem(queue_name, queue_member) or 0)
            ttl = await redis.ttl(f"arq:in-progress:{job_id}")
            if isinstance(ttl, int) and ttl >= min_ttl:
                removed_in_progress += int(await redis.delete(f"arq:in-progress:{job_id}") or 0)
        except Exception as exc:
            emit_execution_trace(
                "arq.queue_orphan_cleanup",
                status="error",
                queue_name=queue_name,
                scan_limit=normalized_limit,
                scanned_count=scanned,
                removed_count=removed,
                removed_in_progress_count=removed_in_progress,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            logger.warning("[ArqQueueCleanup] failed to remove orphan queue=%s job_id=%s: %s", queue_name, job_id, exc)
            return removed

    try:
        async for key in redis.scan_iter("arq:in-progress:*", count=normalized_limit):
            scanned_in_progress += 1
            if scanned_in_progress > normalized_limit:
                break
            key_text = key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)
            job_id = key_text.removeprefix("arq:in-progress:")
            if not job_id:
                continue
            exists = await redis.exists(f"arq:job:{job_id}")
            if exists:
                continue
            ttl = await redis.ttl(key)
            if isinstance(ttl, int) and ttl >= min_ttl:
                removed_in_progress += int(await redis.delete(key) or 0)
    except Exception as exc:
        emit_execution_trace(
            "arq.queue_orphan_cleanup",
            status="error",
            queue_name=queue_name,
            scan_limit=normalized_limit,
            scanned_count=scanned,
            removed_count=removed,
            scanned_in_progress_count=scanned_in_progress,
            removed_in_progress_count=removed_in_progress,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        logger.warning("[ArqQueueCleanup] failed to scan in-progress markers queue=%s: %s", queue_name, exc)
        return _total_removed()

    emit_execution_trace(
        "arq.queue_orphan_cleanup",
        status="ok",
        queue_name=queue_name,
        scan_limit=normalized_limit,
        scanned_count=scanned,
        removed_count=removed,
        scanned_in_progress_count=scanned_in_progress,
        removed_in_progress_count=removed_in_progress,
        scanned_payload_count=scanned_payload_count,
        payload_deserialize_failure_count=payload_deserialize_failure_count,
        scanned_executionless_cron_count=scanned_executionless_cron_count,
        stale_executionless_cron_min_age_seconds=stale_cron_min_age,
        terminal_cleanup_enabled=bool(cleanup_terminal_execution_jobs and db_session is not None),
        removed_terminal_queue_count=removed_terminal_queue,
        removed_terminal_in_progress_count=removed_terminal_in_progress,
        removed_terminal_payload_count=removed_terminal_payload,
        removed_executionless_cron_queue_count=removed_executionless_cron_queue,
        removed_executionless_cron_in_progress_count=removed_executionless_cron_in_progress,
        removed_executionless_cron_payload_count=removed_executionless_cron_payload,
    )
    if _total_removed():
        # Routine terminal/executionless sweeps are normal housekeeping; only
        # true orphan removals (queue_orphans / in_progress_orphans) warrant a
        # WARNING. Log successful routine sweeps at INFO so the warning stream
        # keeps signal.
        log_method = logger.warning if (removed or removed_in_progress) else logger.info
        log_method(
            "[ArqQueueCleanup] removed queue_orphans=%s in_progress_orphans=%s terminal_queue=%s terminal_in_progress=%s terminal_payload=%s executionless_cron_queue=%s executionless_cron_in_progress=%s executionless_cron_payload=%s from queue=%s",
            removed,
            removed_in_progress,
            removed_terminal_queue,
            removed_terminal_in_progress,
            removed_terminal_payload,
            removed_executionless_cron_queue,
            removed_executionless_cron_in_progress,
            removed_executionless_cron_payload,
            queue_name,
        )
    return _total_removed()
