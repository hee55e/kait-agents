"""Ordered teardown for one execution run's tasks, input and tool context.

The runner owns task creation and the outer identity-token finally. The lease
owner keeps atomic lease mutation; this module owns its teardown DB phase.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from uuid import UUID

from kait_os_main.core.execution.input_injection_registry import clear_execution_input_injections
from kait_os_main.services.execution.pending_input_runtime_state import clear_execution_pending_input_injection_state
from kait_os_main.services.execution.pending_input_runtime_sync import publish_execution_pending_input_runtime_snapshot
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger("kait_os_main.services.execution.execution_runner")


async def _release_execution_lease_if_terminal(
    execution_id: str,
    *,
    process_identity: ExecutionProcessIdentity,
) -> None:
    from kait_os_main.services.execution import execution_lease
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        released = await execution_lease.release_execution_lease(
            db,
            execution_id=UUID(execution_id),
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
        )
        if released:
            await db.commit()


async def _cleanup_execution_run_runtime(
    *,
    execution_id: str,
    process_identity: ExecutionProcessIdentity,
    heartbeat_task: asyncio.Task[None] | None,
    cancel_watch_task: asyncio.Task[dict[str, object] | None] | None,
) -> None:
    """Final runner cleanup phase for request-scoped runtime state."""
    clear_execution_input_injections(execution_id)
    from kait_os_main.services.conversation.interaction import (
        clear_direct_personal_ephemeral_payload,
    )

    clear_direct_personal_ephemeral_payload(execution_id)
    # The heartbeat and pending-input cleanup both lock execution ownership
    # rows. Stop the recurring writer first so cleanup cannot queue behind a
    # renewal from its own run while the worker is already unwinding.
    if heartbeat_task:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        except Exception as heartbeat_exc:
            # The heartbeat may have already failed before cancellation landed
            # (e.g. a renewal tick racing our own terminalization). Cleanup runs
            # after the execution outcome is decided; propagating here would
            # convert a finished job into an arq failure and trigger retries.
            logger.warning(
                "[ExecutionRunner] Heartbeat task ended with %s during cleanup for %s: %s",
                type(heartbeat_exc).__name__,
                mask_identifier(execution_id),
                heartbeat_exc,
            )
    cleared_pending_runtime_state = await clear_execution_pending_input_injection_state(execution_id)
    if cleared_pending_runtime_state:
        await publish_execution_pending_input_runtime_snapshot(
            execution_id,
            source="execution_runner_pending_input_cleared",
        )
    if cancel_watch_task:
        cancel_watch_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await cancel_watch_task
    try:
        await _release_execution_lease_if_terminal(
            execution_id,
            process_identity=process_identity,
        )
    except Exception as release_exc:
        logger.warning(
            "[ExecutionRunner] Terminal lease release skipped for %s: %s",
            mask_identifier(execution_id),
            release_exc,
        )
    try:
        from kait_os_main.services.tools.tool_executor_service import reset_tool_context
        from kait_os_main.tools.tool_registry import clear_request_utcp_manuals

        reset_tool_context()
        clear_request_utcp_manuals()
    except Exception as cleanup_exc:
        logger.debug("[ExecutionRunner] Context cleanup skipped: %s", cleanup_exc)
