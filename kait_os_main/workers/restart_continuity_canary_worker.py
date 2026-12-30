"""Process-local ARQ settings for the isolated restart-continuity canary.

This adapter intentionally reuses the graph task/runtime implementation while
removing fleet-wide periodic work. It is safe only with the harness-provided
run-scoped queue and explicit startup-recovery disable environment.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.services.execution import execution_lease
from kait_os_main.services.execution.process_identity import build_execution_process_identity
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt,
    bind_session_runnable_slot_receipt,
    reset_session_runnable_slot_receipt,
)
from kait_os_main.workers.graph_worker import WorkerSettings as GraphWorkerSettings
from kait_os_main.workers.graph_worker import execute_graph_task, resolve_graph_worker_queue_name


async def hold_restart_continuity_source_task(
    _ctx: dict[str, object],
    execution_id: str,
    _queue_ready_at: str | None = None,
) -> dict[str, object]:
    """Claim one fresh canary source and hold its real lease until exact process death."""

    identity = build_execution_process_identity(
        component="restart-continuity-canary-source"
    )
    lease_ttl_seconds = max(
        2,
        int(os.getenv("KAIT_RESTART_CONTINUITY_CANARY_SOURCE_LEASE_TTL_SECONDS", "8")),
    )
    renew_interval_seconds = max(
        0.1,
        float(
            os.getenv(
                "KAIT_RESTART_CONTINUITY_CANARY_SOURCE_LEASE_RENEW_INTERVAL_SECONDS",
                str(lease_ttl_seconds / 3),
            )
        ),
    )
    execution_uuid = UUID(str(execution_id))
    slot_receipt: SessionRunnableSlotReceipt | None = None
    async with AsyncSessionLocal() as db:
        claimed = await execution_lease.claim_execution_lease(
            db,
            execution_id=execution_uuid,
            lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
            lease_ttl_seconds=lease_ttl_seconds,
        )
        if claimed is None:
            raise RuntimeError(
                f"restart continuity canary source claim rejected: {execution_id}"
            )
        candidate_receipt = getattr(claimed, "_session_runnable_slot_receipt", None)
        if claimed.session_id is not None:
            if not isinstance(candidate_receipt, SessionRunnableSlotReceipt):
                raise RuntimeError(
                    "restart continuity canary source claim omitted session slot receipt: "
                    f"{execution_id}"
                )
            slot_receipt = candidate_receipt
        await db.commit()

    slot_token = (
        bind_session_runnable_slot_receipt(slot_receipt)
        if slot_receipt is not None
        else None
    )
    try:
        while True:
            await asyncio.sleep(renew_interval_seconds)
            async with AsyncSessionLocal() as db:
                renewed = await execution_lease.renew_execution_lease(
                    db,
                    execution_id=execution_uuid,
                    lease_owner=identity.lease_owner,
                    process_generation=identity.process_generation,
                    lease_ttl_seconds=lease_ttl_seconds,
                )
                if not renewed:
                    raise RuntimeError(
                        "restart continuity canary source lease lost: "
                        f"{execution_id}"
                    )
                await db.commit()
    finally:
        if slot_token is not None:
            reset_session_runnable_slot_receipt(slot_token)


async def startup(ctx: dict[str, object]) -> None:
    """Run normal graph-worker startup, then publish exact process identity."""

    await GraphWorkerSettings.on_startup(ctx)
    identity_path_text = str(
        os.getenv("KAIT_RESTART_CONTINUITY_CANARY_WORKER_IDENTITY_PATH") or ""
    ).strip()
    if not identity_path_text:
        return
    identity = build_execution_process_identity(component="graph-worker")
    payload = {
        "schema_version": "kait.restart_continuity_canary.worker_identity.v1",
        "recorded_at": datetime.now(UTC).isoformat(),
        "pid": identity.pid,
        "lease_owner": identity.lease_owner,
        "process_generation": identity.process_generation,
        "queue_name": resolve_graph_worker_queue_name(),
        "process_name": str(os.getenv("KAIT_PROCESS_NAME") or "").strip(),
        "role": str(os.getenv("KAIT_RESTART_CONTINUITY_CANARY_WORKER_ROLE") or "").strip(),
    }
    identity_path = Path(identity_path_text).resolve(strict=False)
    identity_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = identity_path.with_suffix(identity_path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temporary, identity_path)
    ctx["restart_continuity_canary_worker_identity"] = payload


class WorkerSettings:
    """Explicit ARQ projection; ARQ reads only this class's ``__dict__``."""

    redis_settings = GraphWorkerSettings.redis_settings
    functions = [execute_graph_task, hold_restart_continuity_source_task]
    cron_jobs: list[object] = []
    max_jobs = 1
    poll_delay = GraphWorkerSettings.poll_delay
    job_timeout = GraphWorkerSettings.job_timeout
    max_tries = GraphWorkerSettings.max_tries
    retry_delay = GraphWorkerSettings.retry_delay
    on_startup = startup
    on_shutdown = GraphWorkerSettings.on_shutdown
    queue_name = resolve_graph_worker_queue_name()
