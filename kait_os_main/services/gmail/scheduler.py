from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, Callable

from kait_os_main.services.events.trigger_loader_service import should_register_trigger_runtime_in_process

from .watch_service import GmailWatchService, get_gmail_watch_service

logger = logging.getLogger(__name__)

GMAIL_SCHEDULER_INTERVAL_SECONDS = 15 * 60
GMAIL_RENEWAL_THRESHOLD_SECONDS = 24 * 60 * 60
GMAIL_SYNC_INTERVAL_SECONDS = 15 * 60
GMAIL_SCHEDULER_STOP_TIMEOUT_SECONDS = 5.0

_scheduler_task: asyncio.Task[None] | None = None
_scheduler_stop_event: asyncio.Event | None = None


class GmailSchedulerShutdownError(RuntimeError):
    """Raised when the scheduler task is not terminal before its shutdown deadline."""


def _renewal_due(expiration_ms: Any, *, now: datetime | None = None) -> bool:
    try:
        expiration = int(expiration_ms or 0)
    except (TypeError, ValueError):
        return True
    if expiration <= 0:
        return True
    current = now or datetime.now(UTC)
    remaining_seconds = (expiration / 1000.0) - current.timestamp()
    return remaining_seconds <= GMAIL_RENEWAL_THRESHOLD_SECONDS


async def _run_scheduler_cycle(service: GmailWatchService | None = None) -> dict[str, int]:
    watch_service = service or get_gmail_watch_service()
    rows = await watch_service.list_scheduled_connector_states()
    counters = {"scanned": len(rows), "renewed": 0, "synced": 0, "failed": 0}
    now = datetime.now(UTC)

    for row in rows:
        connector_instance_id = str(row.get("connector_instance_id") or "")
        user_id = str(row.get("user_id") or "")
        if not connector_instance_id or not user_id:
            counters["failed"] += 1
            continue
        try:
            if _renewal_due(row.get("expiration_ms"), now=now):
                await watch_service.renew_watch(connector_instance_id=connector_instance_id)
                counters["renewed"] += 1
            elif watch_service.is_sync_due(
                row.get("last_synced_at"),
                now=now,
                interval_seconds=GMAIL_SYNC_INTERVAL_SECONDS,
            ):
                await watch_service.sync_history(
                    user_id=user_id,
                    connector_instance_id=connector_instance_id,
                )
                counters["synced"] += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            counters["failed"] += 1
            logger.warning(
                "Gmail scheduler connector cycle failed: connector_instance_id=%s error_type=%s",
                connector_instance_id,
                exc.__class__.__name__,
            )
    return counters


async def _scheduler_loop(
    *,
    service_factory: Callable[[], GmailWatchService] = get_gmail_watch_service,
) -> None:
    logger.info("Gmail watch scheduler started")
    stop_event = _scheduler_stop_event
    if stop_event is None:
        return
    try:
        while not stop_event.is_set():
            try:
                counters = await _run_scheduler_cycle(service_factory())
                logger.info(
                    "Gmail scheduler cycle completed: scanned=%s renewed=%s synced=%s failed=%s",
                    counters["scanned"],
                    counters["renewed"],
                    counters["synced"],
                    counters["failed"],
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Gmail scheduler cycle failed: error_type=%s", exc.__class__.__name__)
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=GMAIL_SCHEDULER_INTERVAL_SECONDS,
                )
            except TimeoutError:
                pass
    except asyncio.CancelledError:
        logger.info("Gmail watch scheduler cancelled")
        raise
    finally:
        logger.info("Gmail watch scheduler stopped")


async def start_gmail_scheduler() -> dict[str, Any]:
    global _scheduler_task, _scheduler_stop_event

    owns_runtime, reason = should_register_trigger_runtime_in_process()
    if not owns_runtime:
        return {
            "started": False,
            "status": "skipped_non_trigger_owner",
            "reason": reason or "non_trigger_owner_process",
        }
    if _scheduler_task is not None and not _scheduler_task.done():
        return {"started": False, "status": "already_running"}

    _scheduler_stop_event = asyncio.Event()
    _scheduler_task = asyncio.create_task(_scheduler_loop(), name="gmail-watch-scheduler")
    return {"started": True, "status": "started"}


async def stop_gmail_scheduler(
    *,
    timeout_seconds: float = GMAIL_SCHEDULER_STOP_TIMEOUT_SECONDS,
) -> None:
    global _scheduler_task, _scheduler_stop_event

    task = _scheduler_task
    event = _scheduler_stop_event
    if event is not None:
        event.set()
    if task is None:
        _scheduler_stop_event = None
        return

    task.cancel()
    done, _pending = await asyncio.wait(
        {task},
        timeout=max(0.0, float(timeout_seconds)),
        return_when=asyncio.ALL_COMPLETED,
    )
    if task not in done:
        logger.error("Gmail watch scheduler did not reach a terminal state before shutdown deadline")
        raise GmailSchedulerShutdownError(
            "Gmail watch scheduler is still running after the bounded shutdown deadline"
        )

    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        raise GmailSchedulerShutdownError(
            f"Gmail watch scheduler terminated with {type(exc).__name__}"
        ) from exc

    _scheduler_task = None
    _scheduler_stop_event = None


def is_gmail_scheduler_running() -> bool:
    return _scheduler_task is not None and not _scheduler_task.done()


__all__ = [
    "GMAIL_RENEWAL_THRESHOLD_SECONDS",
    "GMAIL_SCHEDULER_INTERVAL_SECONDS",
    "GMAIL_SYNC_INTERVAL_SECONDS",
    "GmailSchedulerShutdownError",
    "_renewal_due",
    "_run_scheduler_cycle",
    "is_gmail_scheduler_running",
    "start_gmail_scheduler",
    "stop_gmail_scheduler",
]
