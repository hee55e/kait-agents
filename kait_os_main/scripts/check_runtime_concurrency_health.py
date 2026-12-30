from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as redis
from kait_os_main.core.config import Config
from kait_os_main.db_models.database import AsyncSessionLocal, engine
from kait_os_main.scripts.audit_execution_identity_callsites import scan_execution_identity_callsites
from kait_os_main.scripts.benchmark_execution_identity_invariants import (
    run_benchmark as run_identity_synthetic_benchmark,
)
from kait_os_main.scripts.check_runtime_identity_invariants import run_audit as run_identity_invariant_audit
from kait_os_main.services.execution.arq_queue_observability import (
    ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS,
    arq_queue_score_age_seconds,
    classify_arq_job_payload,
    cleanup_orphaned_arq_queue_entries,
    is_allowlisted_executionless_cron_job,
)
from sqlalchemy import text

logger = logging.getLogger(__name__)
_TERMINAL_STATUSES = {"completed", "failed", "timeout", "interrupted"}


async def _execution_status(db: Any, execution_id: str | None) -> str | None:
    if not execution_id:
        return None
    row = (
        await db.execute(
            text("SELECT status FROM execution_states WHERE execution_id = :execution_id"),
            {"execution_id": execution_id},
        )
    ).first()
    if row is None:
        return None
    return str(row[0] or "").strip().lower() or None


async def _scan_arq_queue(
    redis_client: Any,
    db: Any,
    *,
    queue_name: str,
    scan_limit: int,
    stale_executionless_cron_min_age_seconds: int = ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS,
) -> dict[str, Any]:
    observed_at = datetime.now(UTC)
    members = await redis_client.zrange(queue_name, 0, max(0, scan_limit - 1), withscores=True)
    missing_payload: list[dict[str, Any]] = []
    terminal_jobs: list[dict[str, Any]] = []
    pending_jobs: list[dict[str, Any]] = []
    in_progress_jobs: list[dict[str, Any]] = []
    undecodable_jobs: list[dict[str, Any]] = []
    payload_deserialize_failures: list[dict[str, Any]] = []
    executionless_cron_jobs: list[dict[str, Any]] = []
    stale_executionless_cron_jobs: list[dict[str, Any]] = []
    other_executionless_jobs: list[dict[str, Any]] = []
    stale_cron_min_age = max(1, int(stale_executionless_cron_min_age_seconds or 1))

    for member, score in members or []:
        job_id = member.decode("utf-8", errors="replace") if isinstance(member, bytes) else str(member)
        payload = await redis_client.get(f"arq:job:{job_id}")
        ttl = await redis_client.ttl(f"arq:in-progress:{job_id}")
        queue_age_seconds = arq_queue_score_age_seconds(score, now=observed_at)
        queue_residence_seconds = round(queue_age_seconds, 3) if queue_age_seconds is not None else None
        is_in_progress = isinstance(ttl, int) and ttl != -2
        base = {
            "job_id": job_id,
            "in_progress_ttl": ttl,
            "queue_residence_seconds": queue_residence_seconds,
            "is_in_progress": is_in_progress,
        }
        if payload is None:
            missing_payload.append(base)
            continue
        payload_info = classify_arq_job_payload(payload)
        if not payload_info["deserialized"]:
            undecodable_jobs.append(base)
            payload_deserialize_failures.append(base)
            continue
        execution_id = payload_info.get("execution_id")
        if not execution_id:
            undecodable_jobs.append(base)
            item = {**base, "function": payload_info.get("function")}
            if is_allowlisted_executionless_cron_job(job_id=job_id, payload_info=payload_info):
                is_stale = bool(
                    is_in_progress
                    and queue_residence_seconds is not None
                    and queue_residence_seconds >= stale_cron_min_age
                )
                cron_item = {**item, "is_stale": is_stale}
                executionless_cron_jobs.append(cron_item)
                if is_stale:
                    stale_executionless_cron_jobs.append(cron_item)
            else:
                other_executionless_jobs.append(item)
            continue
        status = await _execution_status(db, execution_id)
        item = {**base, "execution_id": execution_id, "execution_status": status}
        if status in _TERMINAL_STATUSES:
            terminal_jobs.append(item)
        elif is_in_progress:
            in_progress_jobs.append(item)
        else:
            pending_jobs.append({**item, "ready_wait_seconds": queue_residence_seconds})

    queue_member_count = len(members or [])
    return {
        "queue_name": queue_name,
        "queue_count": queue_member_count,
        "queue_member_count": queue_member_count,
        "pending_queue_count": len(pending_jobs),
        "in_progress_queue_member_count": len(in_progress_jobs),
        "missing_payload_count": len(missing_payload),
        "terminal_job_count": len(terminal_jobs),
        "live_job_count": len(pending_jobs) + len(in_progress_jobs),
        "undecodable_job_count": len(undecodable_jobs),
        "payload_deserialize_failure_count": len(payload_deserialize_failures),
        "executionless_cron_job_count": len(executionless_cron_jobs),
        "stale_executionless_cron_count": len(stale_executionless_cron_jobs),
        "other_executionless_job_count": len(other_executionless_jobs),
        "stale_executionless_cron_min_age_seconds": stale_cron_min_age,
        "missing_payload": missing_payload[:20],
        "terminal_jobs": terminal_jobs[:20],
        "pending_jobs": pending_jobs[:20],
        "in_progress_jobs": in_progress_jobs[:20],
        "live_jobs": [*pending_jobs, *in_progress_jobs][:20],
        "undecodable_jobs": undecodable_jobs[:20],
        "payload_deserialize_failures": payload_deserialize_failures[:20],
        "executionless_cron_jobs": executionless_cron_jobs[:20],
        "stale_executionless_cron_jobs": stale_executionless_cron_jobs[:20],
        "other_executionless_jobs": other_executionless_jobs[:20],
        "measurement_note": "queue_count is ARQ zset membership, not pending backlog; pending readiness wait excludes claimed in-progress jobs",
    }


async def _scan_in_progress(redis_client: Any, *, scan_limit: int, long_ttl_seconds: int) -> dict[str, Any]:
    scanned = 0
    missing_payload_long_ttl: list[dict[str, Any]] = []
    async for key in redis_client.scan_iter("arq:in-progress:*", count=scan_limit):
        scanned += 1
        if scanned > scan_limit:
            break
        key_text = key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)
        job_id = key_text.removeprefix("arq:in-progress:")
        exists = await redis_client.exists(f"arq:job:{job_id}")
        ttl = await redis_client.ttl(key)
        if not exists and isinstance(ttl, int) and ttl >= long_ttl_seconds:
            missing_payload_long_ttl.append({"job_id": job_id, "key": key_text, "ttl": ttl})
    return {
        "scanned_in_progress_count": scanned,
        "missing_payload_long_ttl_count": len(missing_payload_long_ttl),
        "missing_payload_long_ttl": missing_payload_long_ttl[:20],
    }


async def _scan_db_health(db: Any, *, advisory_min_age_minutes: int) -> dict[str, Any]:
    counts = (
        await db.execute(
            text(
                """
                SELECT
                    count(*) FILTER (WHERE state='idle in transaction') AS idle_in_tx,
                    count(*) FILTER (
                        WHERE state='idle in transaction'
                          AND query LIKE 'SELECT pg_try_advisory_lock%'
                    ) AS idle_pg_try_advisory,
                    count(*) FILTER (WHERE state='active') AS active
                FROM pg_stat_activity
                WHERE datname = current_database()
                """
            )
        )
    ).mappings().first()
    samples = (
        await db.execute(
            text(
                """
                SELECT pid, now() - xact_start AS xact_age, wait_event_type, wait_event,
                       left(regexp_replace(query, '\\s+', ' ', 'g'), 180) AS query
                FROM pg_stat_activity
                WHERE datname = current_database()
                  AND state = 'idle in transaction'
                  AND query LIKE 'SELECT pg_try_advisory_lock%'
                  AND pid <> pg_backend_pid()
                  AND xact_start < now() - make_interval(mins => :minutes)
                ORDER BY xact_start ASC NULLS LAST
                LIMIT 20
                """
            ),
            {"minutes": int(advisory_min_age_minutes)},
        )
    ).mappings().all()
    stale_samples = [row for row in samples if str(row.get("wait_event") or "") != "ClientRead"]
    return {
        "idle_in_transaction_count": int(counts.get("idle_in_tx") or 0) if counts else 0,
        "idle_pg_try_advisory_count": int(counts.get("idle_pg_try_advisory") or 0) if counts else 0,
        "active_connection_count": int(counts.get("active") or 0) if counts else 0,
        "old_idle_pg_try_advisory_count": len(stale_samples),
        "old_idle_pg_try_advisory_raw_count": len(samples),
        "old_idle_pg_try_advisory_raw_client_read_count": len(samples) - len(stale_samples),
        "old_idle_pg_try_advisory_samples": [
            {
                "pid": row.get("pid"),
                "xact_age": str(row.get("xact_age")),
                "wait_event_type": row.get("wait_event_type"),
                "wait_event": row.get("wait_event"),
                "query": row.get("query"),
            }
            for row in stale_samples
        ],
    }


async def _scan_recent_goal_errors(db: Any, *, lookback_minutes: int) -> dict[str, Any]:
    rows = (
        await db.execute(
            text(
                """
                SELECT execution_id::text, status, error_info, updated_at
                FROM execution_states
                WHERE updated_at > now() - make_interval(mins => :minutes)
                  AND (
                    coalesce(error_info::text, '') ILIKE '%goal%'
                    OR coalesce(error_info::text, '') ILIKE '%user_id%'
                  )
                ORDER BY updated_at DESC
                LIMIT 20
                """
            ),
            {"minutes": int(lookback_minutes)},
        )
    ).mappings().all()
    return {
        "recent_goal_user_error_count": len(rows),
        "recent_goal_user_errors": [
            {
                "execution_id": row.get("execution_id"),
                "status": row.get("status"),
                "updated_at": row.get("updated_at").isoformat() if row.get("updated_at") else None,
                "error_info": row.get("error_info"),
            }
            for row in rows
        ],
    }


async def run_check(args: argparse.Namespace) -> dict[str, Any]:
    redis_client = redis.from_url(Config.REDIS_URL, decode_responses=False)
    stale_cron_min_age = max(
        1,
        int(
            getattr(
                args,
                "stale_executionless_cron_min_age_seconds",
                ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS,
            )
            or ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS
        ),
    )
    try:
        async with AsyncSessionLocal() as db:
            before = await _scan_arq_queue(
                redis_client,
                db,
                queue_name=args.queue,
                scan_limit=args.scan_limit,
                stale_executionless_cron_min_age_seconds=stale_cron_min_age,
            )
            in_progress = await _scan_in_progress(
                redis_client,
                scan_limit=args.scan_limit,
                long_ttl_seconds=args.long_in_progress_ttl_seconds,
            )
            removed = 0
            if args.cleanup_terminal_arq:
                removed = await cleanup_orphaned_arq_queue_entries(
                    redis_client,
                    logger,
                    queue_name=args.queue,
                    scan_limit=args.scan_limit,
                    db_session=db,
                    cleanup_terminal_execution_jobs=True,
                    stale_executionless_cron_min_age_seconds=stale_cron_min_age,
                )
            after = await _scan_arq_queue(
                redis_client,
                db,
                queue_name=args.queue,
                scan_limit=args.scan_limit,
                stale_executionless_cron_min_age_seconds=stale_cron_min_age,
            )
            db_health = await _scan_db_health(db, advisory_min_age_minutes=args.advisory_min_age_minutes)
            goal_errors = await _scan_recent_goal_errors(db, lookback_minutes=args.goal_error_lookback_minutes)
            identity_audit = await run_identity_invariant_audit(
                argparse.Namespace(lookback_hours=args.identity_lookback_hours, limit=20, json=True)
            )
            identity_callsite_audit = scan_execution_identity_callsites()
            identity_synthetic_benchmark = run_identity_synthetic_benchmark()
    finally:
        await redis_client.aclose()

    findings = []
    if after["missing_payload_count"]:
        findings.append("arq_missing_payload_orphan")
    if after["terminal_job_count"]:
        findings.append("arq_terminal_state_orphan")
    if after["payload_deserialize_failure_count"]:
        findings.append("arq_payload_deserialize_failure")
    if after["stale_executionless_cron_count"]:
        findings.append("arq_stale_executionless_cron_residue")
    if in_progress["missing_payload_long_ttl_count"]:
        findings.append("arq_in_progress_missing_payload_long_ttl")
    if db_health["old_idle_pg_try_advisory_count"]:
        findings.append("db_old_idle_pg_try_advisory_lock")
    if goal_errors["recent_goal_user_error_count"]:
        findings.append("recent_goal_or_user_id_execution_error")
    if not identity_audit.get("ok", False):
        findings.append("execution_identity_invariant_audit_failed")
    if not identity_callsite_audit.get("ok", False):
        findings.append("execution_identity_callsite_audit_failed")
    if not identity_synthetic_benchmark.get("ok", False):
        findings.append("execution_identity_synthetic_benchmark_failed")

    return {
        "ok": not findings,
        "findings": findings,
        "timestamp": datetime.now(UTC).isoformat(),
        "cleanup_terminal_arq_enabled": bool(args.cleanup_terminal_arq),
        "cleanup_removed_count": removed,
        "arq_before": before,
        "arq_after": after,
        "in_progress": in_progress,
        "db_health": db_health,
        "goal_errors": goal_errors,
        "identity_audit": identity_audit,
        "identity_callsite_audit": identity_callsite_audit,
        "identity_synthetic_benchmark": identity_synthetic_benchmark,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check Redis/ARQ/DB concurrency health for KAIT runtime.")
    parser.add_argument("--queue", default="kait:graph")
    parser.add_argument("--scan-limit", type=int, default=1000)
    parser.add_argument("--long-in-progress-ttl-seconds", type=int, default=60 * 60 * 24)
    parser.add_argument(
        "--stale-executionless-cron-min-age-seconds",
        type=int,
        default=ARQ_STALE_EXECUTIONLESS_CRON_MIN_AGE_SECONDS,
    )
    parser.add_argument("--advisory-min-age-minutes", type=int, default=10)
    parser.add_argument("--goal-error-lookback-minutes", type=int, default=120)
    parser.add_argument("--identity-lookback-hours", type=int, default=24)
    parser.add_argument("--cleanup-terminal-arq", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args()
    async def _main_async() -> dict[str, Any]:
        try:
            return await run_check(args)
        finally:
            await engine.dispose()

    result = asyncio.run(_main_async())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
